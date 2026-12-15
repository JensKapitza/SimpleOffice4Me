"""Private viewer lifecycle tests; no desktop, user data or network traffic."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import unittest
from unittest.mock import AsyncMock, Mock, patch

from flask import Flask, g

from app import screen_share
from app.screen_headless_worker import run_headless_view


OFFER = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=sendonly\r\n"


class HeadlessWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        screen_share._sessions.clear()
        self.addCleanup(screen_share._sessions.clear)
        self.peer = Mock(offer=OFFER, accept_receiver_signal=AsyncMock())
        self.stopped = Mock()
        self.created = asyncio.Queue()
        self.app = Flask(__name__)
        self.app.config["TESTING"] = True
        self.app.register_blueprint(screen_share.bp)
        self.user = {"id": "owner", "is_disabled": False}
        self.app.before_request(lambda: setattr(g, "user", self.user))

    @asynccontextmanager
    async def open_peer(self):
        try:
            yield self.peer
        finally:
            self.stopped()

    async def test_owner_close_ends_source_and_peer_not_just_browser_view(self):
        running = asyncio.create_task(run_headless_view(
            "owner", "viewer", self.open_peer, self.created.put_nowait, lifetime_seconds=3))
        session = await asyncio.wait_for(self.created.get(), 1)
        route = f"/screen/api/sessions/{session['session_id']}"
        client = self.app.test_client()
        self.user["id"] = "viewer"
        answer = {"type": "answer", "sdp": "v=0\r\n"}
        self.assertEqual(200, client.post(route+"/signals", json={
            "role": "receiver", "code": session["join_code"], "type": "answer", "payload": answer,
        }).status_code)
        for _ in range(10):
            if self.peer.accept_receiver_signal.await_count:
                break
            await asyncio.sleep(.05)
        self.peer.accept_receiver_signal.assert_awaited_once()
        self.assertEqual(403, client.delete(route).status_code)
        self.stopped.assert_not_called()
        self.user["id"] = "owner"
        with patch.object(screen_share, "audit"):
            self.assertEqual(200, client.delete(route).status_code)
        self.assertEqual("closed", await asyncio.wait_for(running, 1))
        self.stopped.assert_called_once()
        self.assertNotIn(session["session_id"], screen_share._sessions)

    async def test_hard_timeout_ends_worker_even_without_http_requests(self):
        self.assertEqual("expired", await run_headless_view(
            "owner", "viewer", self.open_peer, self.created.put_nowait, lifetime_seconds=.05))
        session = self.created.get_nowait()
        self.assertNotIn(session["session_id"], screen_share._sessions)
        self.stopped.assert_called_once()

    async def test_worker_failure_and_cancellation_always_close_managed_session(self):
        for failure in (RuntimeError("test"), asyncio.CancelledError()):
            with self.subTest(failure=type(failure).__name__):
                self.stopped.reset_mock()
                def fail_after_registration(_):
                    raise failure
                with self.assertRaises(type(failure)):
                    await run_headless_view("owner", "viewer", self.open_peer, fail_after_registration)
                self.assertEqual({}, screen_share._sessions)
                self.stopped.assert_called_once()

    async def test_capacity_limit_never_opens_peer(self):
        with patch.object(screen_share, "_MAX_SESSIONS", 0):
            self.assertEqual("limit", await run_headless_view(
                "owner", "viewer", self.open_peer, self.created.put_nowait))
        self.assertTrue(self.created.empty())
        self.stopped.assert_not_called()

    async def test_pending_start_consumes_slot_and_releases_after_cancellation(self):
        started = asyncio.Event()
        open_count = 0

        @asynccontextmanager
        async def starting():
            nonlocal open_count
            open_count += 1
            started.set()
            await asyncio.Event().wait()
            yield self.peer

        with patch.object(screen_share, "_MAX_SESSIONS_PER_USER", 1):
            first = asyncio.create_task(run_headless_view(
                "owner", "viewer", starting, self.created.put_nowait))
            try:
                await asyncio.wait_for(started.wait(), 1)
                self.assertEqual("limit", await run_headless_view(
                    "owner", "other-viewer", starting, self.created.put_nowait))
                self.assertEqual(1, open_count)
                self.assertTrue(self.created.empty())
                self.assertIsNone(screen_share._new_session("owner"))
            finally:
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
            self.assertEqual({}, screen_share._headless_reservations)
            self.assertEqual("expired", await run_headless_view(
                "owner", "viewer", self.open_peer, self.created.put_nowait, lifetime_seconds=.05))
            self.stopped.assert_called_once()
            self.assertEqual({}, screen_share._sessions)

    async def test_failed_peer_start_releases_slot(self):
        @asynccontextmanager
        async def unavailable():
            raise OSError("isolated test")
            yield

        with patch.object(screen_share, "_MAX_SESSIONS", 1):
            with self.assertRaises(OSError):
                await run_headless_view("owner", "viewer", unavailable, self.created.put_nowait)
            self.assertEqual({}, screen_share._headless_reservations)
            with self.assertRaises(ValueError):
                invalid = screen_share.reserve_headless_view("owner", "viewer")
                try:
                    screen_share.register_headless_view("owner", "different", OFFER, reservation=invalid)
                finally:
                    screen_share.release_headless_reservation(invalid)
            self.assertEqual({}, screen_share._sessions)
            self.assertEqual({}, screen_share._headless_reservations)


class CapacityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        screen_share._sessions.clear()
        screen_share._headless_reservations.clear()
        self.addCleanup(screen_share._sessions.clear)
        self.addCleanup(screen_share._headless_reservations.clear)

    async def test_closing_worker_keeps_capacity(self):
        closing, finish = asyncio.Event(), asyncio.Event()
        created = asyncio.Queue()
        peer = Mock(offer=OFFER)

        @asynccontextmanager
        async def slow_close():
            try:
                yield peer
            finally:
                closing.set()
                await finish.wait()

        with patch.object(screen_share, "_MAX_SESSIONS_PER_USER", 1):
            running = asyncio.create_task(run_headless_view("owner", "viewer", slow_close, created.put_nowait))
            try:
                view = await asyncio.wait_for(created.get(), 1)
                self.assertIsNone(screen_share.reserve_headless_view("owner", "other"))
                screen_share._sessions[view["session_id"]]["closed"] = True
                await asyncio.wait_for(closing.wait(), 1)
                self.assertIsNone(screen_share.reserve_headless_view("owner", "other"))
                self.assertIsNone(screen_share._new_session("owner"))
            finally:
                finish.set()
                await asyncio.wait_for(running, 1)
            self.assertEqual({}, screen_share._headless_reservations)
            self.assertIsNotNone(screen_share._new_session("owner"))

    def test_published_worker_counts_once_and_slot_is_one_shot(self):
        with patch.object(screen_share, "_MAX_SESSIONS", 2):
            slot = screen_share.reserve_headless_view("owner", "viewer")
            view = screen_share.register_headless_view("owner", "viewer", OFFER, reservation=slot)
            self.assertIsNotNone(screen_share._new_session("other"))
            self.assertIsNone(screen_share.reserve_headless_view("third", "viewer"))
            screen_share.unregister_headless_view(view["session_id"])
            self.assertIsNone(screen_share.reserve_headless_view("third", "viewer"))
            with self.assertRaises(ValueError):
                screen_share.register_headless_view("owner", "viewer", OFFER, reservation=slot)
            screen_share.release_headless_reservation(slot)
            self.assertIsNotNone(screen_share.reserve_headless_view("third", "viewer"))


class QueuedSignalLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        screen_share._sessions.clear()
        screen_share._headless_reservations.clear()
        self.addCleanup(screen_share._sessions.clear)
        self.addCleanup(screen_share._headless_reservations.clear)

    async def _run_queued_signals(self, ending):
        created = asyncio.Queue()
        started, resume = asyncio.Event(), asyncio.Event()
        received = []
        peer = Mock(offer=OFFER, closed=False)

        async def accept_signal(signal):
            received.append(signal["seq"])
            if len(received) == 1:
                started.set()
                await resume.wait()
            else:
                peer.closed = True

        peer.accept_receiver_signal = accept_signal

        @asynccontextmanager
        async def open_peer():
            yield peer

        running = asyncio.create_task(run_headless_view(
            "owner", "viewer", open_peer, created.put_nowait, lifetime_seconds=3))
        try:
            view = await asyncio.wait_for(created.get(), 1)
            session_id = view["session_id"]
            with screen_share._sessions_lock:
                screen_share._sessions[session_id]["messages"].extend([
                    {"seq": 2, "from": "receiver", "type": "answer", "payload": {"type": "answer", "sdp": "v=0\r\n"}},
                    {"seq": 3, "from": "receiver", "type": "ice", "payload": {"candidate": "synthetic"}},
                ])
            await asyncio.wait_for(started.wait(), 1)
            if ending == "closed":
                with screen_share._sessions_lock:
                    screen_share._sessions[session_id]["closed"] = True
            elif ending == "removed":
                screen_share.unregister_headless_view(session_id)
            elif ending == "expired":
                with screen_share._sessions_lock:
                    screen_share._sessions[session_id]["updated_at"] -= screen_share._SESSION_TTL_SECONDS + 1
            elif ending == "peer":
                peer.closed = True
            resume.set()
            result = await asyncio.wait_for(running, 1)
            self.assertEqual([2, 3] if ending == "open" else [2], received)
            self.assertEqual("closed" if ending in {"closed", "removed", "expired"} else "worker-closed", result)
            self.assertNotIn(session_id, screen_share._sessions)
            self.assertEqual({}, screen_share._headless_reservations)
        finally:
            resume.set()
            if not running.done():
                running.cancel()
            await asyncio.gather(running, return_exceptions=True)

    async def test_close_discards_queued_receiver_signal(self):
        await self._run_queued_signals("closed")

    async def test_removed_session_discards_queued_receiver_signal(self):
        await self._run_queued_signals("removed")

    async def test_closed_media_peer_discards_queued_receiver_signal(self):
        await self._run_queued_signals("peer")

    async def test_open_session_processes_queued_receiver_signals_in_order(self):
        await self._run_queued_signals("open")

    async def test_expired_session_discards_queued_receiver_signal(self):
        await self._run_queued_signals("expired")

    def test_expired_inbox_is_not_read_without_http_purge(self):
        view = screen_share.register_headless_view("owner", "viewer", OFFER)
        session_id = view["session_id"]
        with screen_share._sessions_lock:
            session = screen_share._sessions[session_id]
            session["updated_at"] = 100
            session["messages"].append({"seq": 2, "from": "receiver", "type": "ready", "payload": None})
        with patch.object(screen_share.time, "time", return_value=100 + screen_share._SESSION_TTL_SECONDS):
            self.assertTrue(screen_share.headless_view_is_open(session_id))
            self.assertEqual([2], [signal["seq"] for signal in screen_share.headless_receiver_signals(session_id, 0)])
        with patch.object(screen_share.time, "time", return_value=101 + screen_share._SESSION_TTL_SECONDS):
            self.assertIsNone(screen_share.headless_receiver_signals(session_id, 0))
            self.assertFalse(screen_share.headless_view_is_open(session_id))
        self.assertIn(session_id, screen_share._sessions)


class OfferDirectionTests(unittest.TestCase):
    def setUp(self):
        allocator = patch.object(screen_share, "_new_session", return_value={"view_only": True})
        self.allocate = allocator.start()
        self.addCleanup(allocator.stop)

    def test_media_overrides_session_default(self):
        offer = "v=0\r\na=sendonly\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=sendrecv\r\n"
        with self.assertRaises(ValueError):
            screen_share.register_headless_view("owner", "viewer", offer)
        self.allocate.assert_not_called()

    def test_conflicting_media_directions(self):
        offer = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=sendonly\r\na=recvonly\r\n"
        with self.assertRaises(ValueError):
            screen_share.register_headless_view("owner", "viewer", offer)
        self.allocate.assert_not_called()

    def test_inherited_sendonly(self):
        offer = "v=0\r\na=sendonly\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
        self.assertTrue(screen_share.register_headless_view("owner", "viewer", offer)["view_only"])
        self.allocate.assert_called_once()

    def test_media_sendonly_overrides_session_sendrecv(self):
        offer = "v=0\r\na=sendrecv\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=sendonly\r\n"
        self.assertTrue(screen_share.register_headless_view("owner", "viewer", offer)["view_only"])
        self.allocate.assert_called_once()

    def test_default_sendrecv_rejected(self):
        offer = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
        with self.assertRaises(ValueError):
            screen_share.register_headless_view("owner", "viewer", offer)
        self.allocate.assert_not_called()

    def test_ambiguous_session_direction(self):
        offer = "v=0\r\na=sendonly\r\na=sendrecv\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
        with self.assertRaises(ValueError):
            screen_share.register_headless_view("owner", "viewer", offer)
        self.allocate.assert_not_called()

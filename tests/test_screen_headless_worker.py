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

    async def test_capacity_limit_disposes_peer_without_publishing(self):
        with patch.object(screen_share, "_MAX_SESSIONS", 0):
            self.assertEqual("limit", await run_headless_view(
                "owner", "viewer", self.open_peer, self.created.put_nowait))
        self.assertTrue(self.created.empty())
        self.stopped.assert_called_once()

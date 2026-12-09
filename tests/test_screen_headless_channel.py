"""Signal-only handoff for a pre-authorized local worker."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import socket
import struct
import unittest
from unittest.mock import AsyncMock, Mock

from app.screen_headless_channel import connect_private_channel, serve_private_channel


class HeadlessChannelTests(unittest.IsolatedAsyncioTestCase):
    async def test_offer_answer_and_eof_close_the_media_context(self):
        parent, worker = socket.socketpair()
        handled = asyncio.Event()
        stopped = Mock()

        async def receive(signal):
            self.assertEqual({"type": "answer", "payload": {"type": "answer", "sdp": "example"}}, signal)
            handled.set()

        @asynccontextmanager
        async def opener():
            try:
                yield Mock(offer="offer", accept_receiver_signal=AsyncMock(side_effect=receive),
                           wait_closed=asyncio.Event().wait)
            finally:
                stopped()

        child_task = asyncio.create_task(serve_private_channel(worker, opener, lifetime_seconds=2))
        async with connect_private_channel(parent) as peer:
            self.assertEqual("offer", peer.offer)
            self.assertFalse(peer.closed)
            with self.assertRaisesRegex(ValueError, "Only receiver media"):
                await peer.accept_receiver_signal({"type": "start", "payload": {}})
            await peer.accept_receiver_signal({
                "type": "answer", "seq": 7, "payload": {"type": "answer", "sdp": "example"},
            })
            await asyncio.wait_for(handled.wait(), 1)
        self.assertEqual("closed", await asyncio.wait_for(child_task, 1))
        stopped.assert_called_once()

    async def test_worker_deadline_is_visible_to_the_parent(self):
        parent, worker = socket.socketpair()
        stopped = Mock()

        @asynccontextmanager
        async def opener():
            try:
                yield Mock(offer="offer", wait_closed=asyncio.Event().wait)
            finally:
                stopped()

        child_task = asyncio.create_task(serve_private_channel(worker, opener, lifetime_seconds=.1))
        async with connect_private_channel(parent) as peer:
            self.assertEqual("expired", await asyncio.wait_for(child_task, 1))
            for _ in range(10):
                if peer.closed:
                    break
                await asyncio.sleep(.01)
            self.assertTrue(peer.closed)
        stopped.assert_called_once()

    async def test_ended_media_closes_parent_without_a_receiver_signal(self):
        parent, worker = socket.socketpair()
        ended = asyncio.Event()
        stopped = Mock()

        @asynccontextmanager
        async def opener():
            try:
                yield Mock(offer="offer", wait_closed=ended.wait)
            finally:
                stopped()

        child_task = asyncio.create_task(serve_private_channel(worker, opener, lifetime_seconds=2))
        async with connect_private_channel(parent) as peer:
            self.assertFalse(peer.closed)
            ended.set()
            self.assertEqual("closed", await asyncio.wait_for(child_task, 1))
            for _ in range(10):
                if peer.closed:
                    break
                await asyncio.sleep(.01)
            self.assertTrue(peer.closed)
        stopped.assert_called_once()

    async def test_oversize_offer_prefix_is_rejected_before_body_is_read(self):
        client, producer = socket.socketpair()
        with producer:
            producer.sendall(struct.pack("!I", 1_000_000))
            with self.assertRaisesRegex(ValueError, "frame size"):
                async with connect_private_channel(client):
                    self.fail("Offer unexpectedly accepted")

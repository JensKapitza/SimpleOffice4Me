"""Outbound peer clock transport limits and strict response contract."""
import socket
import unittest
from email.message import Message
from ipaddress import ip_address
from threading import BoundedSemaphore
from urllib.parse import urlsplit
from unittest.mock import MagicMock, patch

from app import federation_remote_clock_client as client


class PeerClockClientTests(unittest.TestCase):
    def test_deadline_interrupts_socket_even_after_response_detaches_it(self):
        origin = "https://clock.example.test"
        connection = MagicMock()
        sock = connection.sock
        reply = MagicMock(status=200)
        reply.headers = Message()
        reply.headers["Content-Type"] = "application/json"
        connection.getresponse.return_value.__enter__.return_value = reply
        timer_callback = None
        timer_instance = MagicMock()

        def timer_factory(delay, action, args):
            self.assertGreater(delay, 0)
            nonlocal timer_callback
            timer_callback = lambda: action(*args)
            return timer_instance

        def read(size):
            connection.sock = None
            self.assertEqual(size, client._MAX_RESPONSE + 1)
            timer_callback()
            raise TimeoutError("synthetic blocked response")

        reply.read.side_effect = read
        with patch.object(client, "resolve_pinned_endpoint", return_value=(
            origin, urlsplit(origin), 443, [ip_address("192.0.2.1")],
        )), patch.object(client, "_connection_for", return_value=connection), patch.object(
            client, "Timer", side_effect=timer_factory,
        ):
            with self.assertRaises(ConnectionError):
                client._read_clock(origin, {})
        sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        timer_instance.cancel.assert_called_once()
        connection.close.assert_called_once()

    def test_busy_slot_releases_after_failure(self):
        with patch.object(client, "_REQUEST_SLOTS", BoundedSemaphore(1)):
            with self.assertRaises(ValueError), client._clock_request_slot():
                with self.assertRaises(ConnectionError), client._clock_request_slot():
                    self.fail("admitted a concurrent request while slot was occupied")
                raise ValueError("synthetic read failure")
            with client._clock_request_slot():
                pass

    def test_rejects_duplicate_fields_or_missing_numeric_offset(self):
        for invalid in (
            b'{"version":1,"kind":"clock","kind":"clock","time":"2026-12-13T04:30:01+05:30","timezone":"IST"}',
            b'{"version":1,"kind":"clock","time":"2026-12-13T04:30:01","timezone":"IST"}',
        ):
            with self.subTest(payload=invalid), self.assertRaises(ValueError):
                client._validated_reply(invalid)

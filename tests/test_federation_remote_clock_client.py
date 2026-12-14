"""Outbound peer clock transport limits and strict response contract."""
import http.client
import io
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


class PeerClockFramingTests(unittest.TestCase):
    payload = b'{"version":1,"kind":"clock","time":"2026-12-13T04:30:01+05:30","timezone":"IST"}'

    def read_response(self, framing, body):
        origin = "https://clock.example.test"
        sock = MagicMock()
        sock.makefile.return_value = io.BytesIO(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
            + framing + b"\r\n" + body
        )
        reply = http.client.HTTPResponse(sock)
        reply.begin()
        connection = MagicMock()
        connection.getresponse.return_value = reply
        with patch.object(client, "resolve_pinned_endpoint", return_value=(
            origin, urlsplit(origin), 443, [ip_address("192.0.2.1")],
        )), patch.object(client, "_connection_for", return_value=connection), patch.object(
            client, "host_header", return_value="clock.example.test",
        ), patch.object(client, "Timer") as timer:
            try:
                return client._read_clock(origin, {})
            finally:
                timer.return_value.cancel.assert_called_once()
                connection.close.assert_called_once()

    def test_short_content_length_is_rejected_even_with_valid_json(self):
        framing = f"Content-Length: {len(self.payload) + 10}\r\n".encode("ascii")
        with self.assertRaisesRegex(ValueError, "invalid clock response"):
            self.read_response(framing, self.payload)

    def test_complete_content_length_is_accepted(self):
        framing = f"Content-Length: {len(self.payload)}\r\n".encode("ascii")
        self.assertEqual(self.payload, self.read_response(framing, self.payload))

    def test_close_delimited_and_chunked_responses_are_accepted(self):
        self.assertEqual(self.payload, self.read_response(b"", self.payload))
        chunk = f"{len(self.payload):x}\r\n".encode("ascii") + self.payload + b"\r\n0\r\n\r\n"
        self.assertEqual(self.payload, self.read_response(b"Transfer-Encoding: chunked\r\n", chunk))

    def test_truncated_chunked_response_is_rejected(self):
        chunk = f"{len(self.payload):x}\r\n".encode("ascii") + self.payload + b"\r\n"
        with self.assertRaises(ConnectionError):
            self.read_response(b"Transfer-Encoding: chunked\r\n", chunk)

    def test_invalid_or_ambiguous_content_lengths_are_rejected(self):
        size = len(self.payload)
        for header in (
            b"Content-Length: invalid\r\n",
            b"Content-Length: -1\r\n",
            f"Content-Length: +{size}\r\n".encode("ascii"),
            f"Content-Length: {size}, {size + 1}\r\n".encode("ascii"),
            f"Content-Length: {size}\r\nContent-Length: {size + 1}\r\n".encode("ascii"),
        ):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "invalid clock response"):
                self.read_response(header, self.payload)

    def test_transfer_encoding_must_be_unambiguous_and_supported(self):
        chunk = f"{len(self.payload):x}\r\n".encode("ascii") + self.payload + b"\r\n0\r\n\r\n"
        for header, body in (
            (b"Transfer-Encoding: gzip\r\n", self.payload),
            (b"Transfer-Encoding: chunked, gzip\r\n", self.payload),
            (b"Transfer-Encoding: chunked\r\nTransfer-Encoding: gzip\r\n", chunk),
            (b"Transfer-Encoding: chunked\r\nContent-Length: 1\r\n", chunk),
        ):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "invalid clock response"):
                self.read_response(header, body)

    def test_malformed_or_folded_headers_are_rejected(self):
        for header in (
            b"Bad header\r\nContent-Length: 1000\r\n",
            b"Content-Length : 1000\r\n",
            b" Content-Length: 1000\r\n",
        ):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "invalid clock response"):
                self.read_response(header, self.payload)

    def test_duplicate_content_type_is_rejected(self):
        for header in (b"Content-Type: text/html\r\n", b"Content-Type: application/json\r\n"):
            with self.subTest(header=header), self.assertRaisesRegex(ValueError, "invalid clock response"):
                self.read_response(header, self.payload)

    def test_regular_headers_still_work(self):
        self.assertEqual(self.payload, self.read_response(b"X-Trace: fixture\r\n", self.payload))
        self.assertEqual(self.payload, self.read_response(f"Content-Length: {len(self.payload)}\r\n".encode(), self.payload))
        chunk = f"{len(self.payload):x}\r\n".encode() + self.payload + b"\r\n0\r\n\r\n"
        self.assertEqual(self.payload, self.read_response(b"Transfer-Encoding: chunked\r\n", chunk))

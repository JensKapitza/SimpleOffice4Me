"""Reject oversized declared peer-clock bodies before waiting for any bytes."""
import http.client
import io
import unittest
from unittest.mock import MagicMock

from app import federation_remote_clock_client as client


class PeerClockDeclaredSizeTests(unittest.TestCase):
    def response(self, size):
        sock = MagicMock()
        sock.makefile.return_value = io.BytesIO(
            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {size}\r\n\r\n".encode("ascii")
        )
        reply = http.client.HTTPResponse(sock)
        reply.begin()
        self.addCleanup(reply.close)
        return reply

    def test_declared_length_above_limit_is_rejected_before_body_read(self):
        for size in (client._MAX_RESPONSE + 1, 10_000_000):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "invalid clock response"):
                client._validate_framing(self.response(size))

    def test_declared_length_at_limit_is_allowed(self):
        client._validate_framing(self.response(client._MAX_RESPONSE))

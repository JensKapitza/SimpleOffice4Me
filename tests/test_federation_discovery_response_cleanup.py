"""Discovery must release responses even when the server closes the connection."""
import http.client
import socket
import unittest
from unittest.mock import patch

from app import federation_discovery_endpoint as endpoint


class FederationDiscoveryResponseCleanupTests(unittest.TestCase):
    def _fetch(self, wire_response, expected_error=None):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        client.settimeout(2)
        server.settimeout(2)
        server.sendall(wire_response)
        server.shutdown(socket.SHUT_WR)
        connection = http.client.HTTPConnection("127.0.0.1", timeout=2)
        self.addCleanup(connection.close)
        connection.sock = client
        original_getresponse = connection.getresponse
        responses = []

        def getresponse():
            response = original_getresponse()
            self.addCleanup(response.close)
            responses.append(response)
            return response

        with patch.object(
            connection, "getresponse", side_effect=getresponse,
        ), patch.object(endpoint, "_connection_for", return_value=connection):
            if expected_error is None:
                profile = endpoint.fetch_discovery_profile(
                    "http://127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                )
                self.assertEqual({"peer_id": "synthetic"}, profile)
            else:
                with self.assertRaisesRegex(ValueError, expected_error):
                    endpoint.fetch_discovery_profile(
                        "http://127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                    )
        self.assertEqual(1, len(responses))
        self.assertTrue(responses[0].will_close)
        self.assertIsNone(connection.sock)
        self.assertTrue(responses[0].isclosed())
        self.assertEqual(-1, client.fileno())

    def test_non_success_status_closes_detached_response(self):
        self._fetch(
            b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 4\r\n\r\nbusy",
            "unexpected HTTP status",
        )

    def test_successful_profile_closes_detached_response(self):
        self._fetch(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 23\r\n\r\n"
            b'{"peer_id":"synthetic"}',
        )

    def test_truncated_content_length_rejects_even_valid_json(self):
        self._fetch(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 24\r\n\r\n"
            b'{"peer_id":"synthetic"}',
            "peer discovery response is incomplete",
        )

    def test_close_delimited_profile_remains_supported(self):
        self._fetch(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"
            b'{"peer_id":"synthetic"}',
        )

    def test_chunked_profile_remains_supported(self):
        self._fetch(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n"
            b'17\r\n{"peer_id":"synthetic"}\r\n0\r\n\r\n',
        )

    def test_truncated_chunked_profile_is_incomplete(self):
        self._fetch(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n"
            b'17\r\n{"peer_id":"synthetic"}\r\n',
            "peer discovery response is incomplete",
        )

    def test_truncated_https_chunked_profile_does_not_fall_back_to_http(self):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        client.settimeout(2)
        server.settimeout(2)
        server.sendall(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nTransfer-Encoding: chunked\r\n\r\n"
            b'17\r\n{"peer_id":"synthetic"}\r\n',
        )
        server.shutdown(socket.SHUT_WR)
        connection = http.client.HTTPConnection("127.0.0.1", timeout=2)
        self.addCleanup(connection.close)
        connection.sock = client
        with patch.object(
            endpoint, "_connection_for",
            side_effect=[connection, AssertionError("unexpected HTTP fallback")],
        ) as connect:
            with self.assertRaisesRegex(ValueError, "peer discovery response is incomplete"):
                endpoint.fetch_discovery_profile_auto(
                    "127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                )
            connect.assert_called_once_with("https", "127.0.0.1", 443, "127.0.0.1", 2)
        self.assertEqual(-1, client.fileno())

    def test_https_body_timeout_does_not_fall_back_to_http(self):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        client.settimeout(0.1)
        server.settimeout(2)
        server.sendall(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 23\r\n\r\n"
            b'{"peer_id":',
        )
        # Leave the server open: the HTTP response has begun, but the body stalls.
        connection = http.client.HTTPConnection("127.0.0.1", timeout=0.1)
        self.addCleanup(connection.close)
        connection.sock = client
        with patch.object(
            endpoint, "_connection_for",
            side_effect=[connection, AssertionError("unexpected HTTP fallback")],
        ) as connect:
            with self.assertRaisesRegex(ValueError, "peer discovery response could not be read") as failure:
                endpoint.fetch_discovery_profile_auto(
                    "127.0.0.1", timeout=0.1, allow_private=False, allow_loopback=True,
                )
            self.assertIsInstance(failure.exception.__cause__, TimeoutError)
            connect.assert_called_once_with("https", "127.0.0.1", 443, "127.0.0.1", 0.1)
        self.assertEqual(-1, client.fileno())

    def test_declared_oversized_profile_is_rejected_before_body_read(self):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        client.settimeout(0.1)
        server.settimeout(2)
        server.sendall(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
            + str(endpoint._MAX_DISCOVERY_RESPONSE + 1).encode("ascii") + b"\r\n\r\n"
        )
        # The server deliberately leaves its write side open without a body.
        connection = http.client.HTTPConnection("127.0.0.1", timeout=0.1)
        self.addCleanup(connection.close)
        connection.sock = client
        with patch.object(endpoint, "_connection_for", return_value=connection), patch.object(
            http.client.HTTPResponse, "read", autospec=True, side_effect=AssertionError("body must not be read"),
        ) as read:
            with self.assertRaisesRegex(ValueError, "peer discovery response is too large"):
                endpoint.fetch_discovery_profile(
                    "https://127.0.0.1", timeout=0.1, allow_private=False, allow_loopback=True,
                )
            read.assert_not_called()
        self.assertEqual(-1, client.fileno())

    def test_exact_limit_remains_supported(self):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        client.settimeout(0.1)
        server.settimeout(2)
        body = b'{}'
        server.sendall(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 2\r\n\r\n" + body
        )
        server.shutdown(socket.SHUT_WR)
        connection = http.client.HTTPConnection("127.0.0.1", timeout=0.1)
        self.addCleanup(connection.close)
        connection.sock = client
        with patch.object(endpoint, "_MAX_DISCOVERY_RESPONSE", 2), patch.object(
            endpoint, "_connection_for", return_value=connection,
        ):
            self.assertEqual({}, endpoint.fetch_discovery_profile(
                "http://127.0.0.1", timeout=0.1, allow_private=False, allow_loopback=True,
            ))
        self.assertEqual(-1, client.fileno())

    def test_invalid_http_framing_is_rejected(self):
        body = b'{"peer_id":"synthetic"}'
        chunked = b'17\r\n' + body + b'\r\n0\r\n\r\n'
        for headers, payload in (
            (b"Content-Length: -1\r\n", body),
            (b"Content-Length: +23\r\n", body),
            (b"Content-Length: 23\r\nContent-Length: 24\r\n", body),
            (b"Content-Length: 23, 23\r\n", body),
            (b"Transfer-Encoding: gzip\r\n", body),
            (b"Transfer-Encoding: chunked\r\nTransfer-Encoding: gzip\r\n", chunked),
            (b"Transfer-Encoding: chunked\r\nContent-Length: 23\r\n", chunked),
        ):
            with self.subTest(headers=headers):
                self._fetch(
                    b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + headers + b"\r\n" + payload,
                    "invalid HTTP framing",
                )

    def test_malformed_header_block_cannot_hide_response_length(self):
        for headers in (
            b"Broken header\r\nContent-Length: 24\r\n",
            b"Content-Length : 24\r\n",
        ):
            with self.subTest(headers=headers):
                self._fetch(
                    b"HTTP/1.1 200 OK\r\nConnection: close\r\n" + headers + b"\r\n"
                    b'{"peer_id":"synthetic"}',
                    "invalid HTTP framing",
                )

    def test_well_formed_extension_headers_remain_supported(self):
        self._fetch(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nX-Example: valid\r\nContent-Length: 23\r\n\r\n"
            b'{"peer_id":"synthetic"}',
        )

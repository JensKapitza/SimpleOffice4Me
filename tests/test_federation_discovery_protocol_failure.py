"""Malformed discovery HTTP responses must not trigger transport fallback."""
import http.client
import socket
import ssl
import unittest
from unittest.mock import patch

from app import federation_discovery_endpoint as endpoint


class FederationDiscoveryProtocolFailureTests(unittest.TestCase):
    def _connection(self, wire_response):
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
        return connection, client

    def test_malformed_https_response_does_not_fall_back_to_http(self):
        for wire_response in (
            b"not an HTTP status\r\n",
            b"HTTP/1.1 200 OK\r\n" + b"X-Example: valid\r\n" * 101 + b"\r\n",
        ):
            with self.subTest(wire_prefix=wire_response[:40]):
                connection, client = self._connection(wire_response)
                with patch.object(
                    endpoint, "_connection_for",
                    side_effect=[connection, AssertionError("unexpected HTTP fallback")],
                ) as connect:
                    with self.assertRaisesRegex(ValueError, "invalid HTTP response"):
                        endpoint.fetch_discovery_profile_auto(
                            "127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                        )
                    connect.assert_called_once_with("https", "127.0.0.1", 443, "127.0.0.1", 2)
                self.assertEqual(-1, client.fileno())

    def test_local_tls_context_error_does_not_fall_back(self):
        for error in (
            OSError("synthetic local configuration failure"),
            ssl.SSLError("synthetic context failure"),
        ):
            with self.subTest(error=type(error).__name__), patch.object(
                endpoint.ssl, "create_default_context", side_effect=error,
            ), patch.object(
                endpoint.http.client, "HTTPConnection",
                side_effect=AssertionError("unexpected HTTP fallback"),
            ) as plain:
                with self.assertRaisesRegex(ConnectionError, "TLS context initialization failed"):
                    endpoint.fetch_discovery_profile_auto(
                        "8.8.8.8", timeout=1, allow_private=False, allow_loopback=False,
                    )
                plain.assert_not_called()

    def test_disconnect_before_response_retains_transport_fallback(self):
        first, first_client = self._connection(b"")
        second, second_client = self._connection(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 23\r\n\r\n"
            b'{"peer_id":"synthetic"}',
        )
        with patch.object(endpoint, "_connection_for", side_effect=[first, second]) as connect:
            self.assertEqual(
                {"peer_id": "synthetic", "base_url": "http://127.0.0.1"},
                endpoint.fetch_discovery_profile_auto(
                    "127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                ),
            )
            self.assertEqual(["https", "http"], [call.args[0] for call in connect.call_args_list])
        self.assertEqual(-1, first_client.fileno())
        self.assertEqual(-1, second_client.fileno())

    def test_response_header_timeout_does_not_fall_back(self):
        for prefix in (b"", b"HTTP/1.1 200 OK\r\nContent-Length: 23\r\n"):
            with self.subTest(prefix=prefix), patch.object(endpoint, "_connection_for") as connect:
                client, server = socket.socketpair()
                with client, server:
                    client.settimeout(0.1)
                    server.sendall(prefix)
                    connection = http.client.HTTPConnection("127.0.0.1", timeout=0.1)
                    connection.sock = client
                    connect.side_effect = [connection, AssertionError("unexpected HTTP fallback")]
                    try:
                        with self.assertRaisesRegex(ValueError, "response headers timed out"):
                            endpoint.fetch_discovery_profile_auto(
                                "127.0.0.1", timeout=0.1, allow_private=False, allow_loopback=True,
                            )
                        connect.assert_called_once_with("https", "127.0.0.1", 443, "127.0.0.1", 0.1)
                        self.assertEqual(-1, client.fileno())
                    finally:
                        connection.close()

    def test_connect_timeout_before_request_retains_transport_fallback(self):
        first = http.client.HTTPConnection("127.0.0.1", timeout=0.1)
        self.addCleanup(first.close)
        second, second_client = self._connection(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 23\r\n\r\n"
            b'{"peer_id":"synthetic"}',
        )
        with patch.object(first, "connect", side_effect=TimeoutError("synthetic connect timeout")), patch.object(
            endpoint, "_connection_for", side_effect=[first, second],
        ) as connect:
            self.assertEqual(
                {"peer_id": "synthetic", "base_url": "http://127.0.0.1"},
                endpoint.fetch_discovery_profile_auto(
                    "127.0.0.1", timeout=0.1, allow_private=False, allow_loopback=True,
                ),
            )
            self.assertEqual(["https", "http"], [call.args[0] for call in connect.call_args_list])
        self.assertEqual(-1, second_client.fileno())

    def test_response_header_read_errors_do_not_fall_back(self):
        for error in (
            ConnectionResetError("synthetic reset while reading headers"),
            ssl.SSLError("synthetic TLS read failure"),
            OSError("synthetic read failure"),
        ):
            with self.subTest(error=type(error).__name__):
                connection, client = self._connection(b"")
                with patch.object(connection, "getresponse", side_effect=error), patch.object(
                    endpoint, "_connection_for",
                    side_effect=[connection, AssertionError("unexpected HTTP fallback")],
                ) as connect:
                    with self.assertRaisesRegex(ValueError, "response headers could not be read") as failure:
                        endpoint.fetch_discovery_profile_auto(
                            "127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                        )
                    self.assertIs(error, failure.exception.__cause__)
                    connect.assert_called_once_with("https", "127.0.0.1", 443, "127.0.0.1", 2)
                self.assertEqual(-1, client.fileno())

    def test_response_certificate_error_preserves_specific_diagnosis(self):
        connection, client = self._connection(b"")
        with patch.object(
            connection, "getresponse", side_effect=ssl.SSLCertVerificationError("synthetic certificate failure"),
        ), patch.object(
            endpoint, "_connection_for",
            side_effect=[connection, AssertionError("unexpected HTTP fallback")],
        ) as connect:
            with self.assertRaisesRegex(ConnectionError, "TLS certificate verification failed"):
                endpoint.fetch_discovery_profile_auto(
                    "127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                )
            connect.assert_called_once_with("https", "127.0.0.1", 443, "127.0.0.1", 2)
        self.assertEqual(-1, client.fileno())

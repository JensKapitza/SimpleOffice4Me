"""The IP-pinned HTTPS transport shares one TCP/TLS connection budget."""
import socket
import ssl
import unittest
from unittest.mock import MagicMock, patch

from app.federation_discovery_endpoint import _PinnedHTTPSConnection


class PinnedHTTPSConnectDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.connection = _PinnedHTTPSConnection("192.0.2.1", 443, "peer.example.test", 4)
        self.addCleanup(self.connection.close)
        self.assertEqual(ssl.CERT_REQUIRED, self.connection._context.verify_mode)
        self.assertTrue(self.connection._context.check_hostname)
        self.raw = MagicMock()
        self.tls = MagicMock()
        self.context = MagicMock()
        self.context.wrap_socket.return_value = self.tls
        self.connection._context = self.context
        self.connection._create_connection = MagicMock(return_value=self.raw)

    def test_tls_receives_only_remaining_tcp_budget(self):
        with patch("time.monotonic", side_effect=[100, 103.5]):
            self.connection.connect()
        self.connection._create_connection.assert_called_once_with(("192.0.2.1", 443), 4, None)
        self.raw.settimeout.assert_called_once_with(0.5)
        self.context.wrap_socket.assert_called_once_with(self.raw, server_hostname="peer.example.test")
        self.tls.settimeout.assert_called_once_with(4)
        self.assertIs(self.connection.sock, self.tls)

    def test_exhausted_budget_closes_raw_socket_without_tls(self):
        with patch("time.monotonic", side_effect=[100, 104]), self.assertRaises(TimeoutError):
            self.connection.connect()
        self.context.wrap_socket.assert_not_called()
        self.raw.close.assert_called_once()
        self.assertIsNone(self.connection.sock)

    def test_tls_failure_closes_raw_socket_and_does_not_retry(self):
        self.context.wrap_socket.side_effect = ssl.SSLCertVerificationError("synthetic failure")
        with patch("time.monotonic", side_effect=[100, 101]), self.assertRaises(ssl.SSLCertVerificationError):
            self.connection.connect()
        self.raw.close.assert_called_once()
        self.context.wrap_socket.assert_called_once_with(self.raw, server_hostname="peer.example.test")
        self.assertIsNone(self.connection.sock)

    def test_unlimited_timeout_retains_blocking_mode(self):
        self.connection.timeout = None
        self.connection.connect()
        self.raw.settimeout.assert_not_called()
        self.tls.settimeout.assert_not_called()
        self.assertIs(self.connection.sock, self.tls)
        self.context.wrap_socket.assert_called_once_with(self.raw, server_hostname="peer.example.test")

    def test_real_tls_handshake_timeout_releases_socket(self):
        connection = _PinnedHTTPSConnection("192.0.2.1", 443, "peer.example.test", 0.1)
        self.addCleanup(connection.close)
        raw, peer = socket.socketpair()
        with raw, peer:
            raw.settimeout(0.1)
            with patch.object(connection, "_create_connection", return_value=raw):
                with self.assertRaises(TimeoutError):
                    connection.connect()
            self.assertIsNone(connection.sock)
            self.assertEqual(-1, raw.fileno())

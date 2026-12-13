"""Remote clock setup and transport error classification."""
import ssl
import unittest
from ipaddress import ip_address
from urllib.parse import urlsplit
from unittest.mock import MagicMock, patch

from app import federation_remote_clock_client as client


class PeerClockSetupTests(unittest.TestCase):
    origin = "https://clock.example.test"

    def target(self):
        return self.origin, urlsplit(self.origin), 443, [ip_address("192.0.2.1")]

    def test_resolver_os_errors_are_transport_failures(self):
        for failure in (OSError("resolver failed"), PermissionError("resolver denied")):
            with self.subTest(failure=failure), patch.object(
                client, "resolve_pinned_endpoint", side_effect=failure,
            ), patch.object(client, "_connection_for") as factory:
                with self.assertRaisesRegex(ConnectionError, "clock peer unavailable"):
                    client._read_clock(self.origin, {})
                factory.assert_not_called()

    def test_tls_context_setup_failure_is_transport_failure(self):
        with patch.object(client, "resolve_pinned_endpoint", return_value=self.target()), patch.object(
            client, "_connection_for", side_effect=ssl.SSLError("context unavailable"),
        ):
            with self.assertRaisesRegex(ConnectionError, "clock peer unavailable"):
                client._read_clock(self.origin, {})

    def test_socket_permission_failure_is_not_peer_denial(self):
        connection = MagicMock()
        connection.connect.side_effect = PermissionError("socket denied")
        with patch.object(client, "resolve_pinned_endpoint", return_value=self.target()), patch.object(
            client, "_connection_for", return_value=connection,
        ):
            with self.assertRaisesRegex(ConnectionError, "clock peer unavailable"):
                client._read_clock(self.origin, {})
        connection.close.assert_called_once()
        connection.request.assert_not_called()

    def test_http_denials_remain_permission_errors(self):
        for status in (401, 403, 404):
            with self.subTest(status=status):
                connection = MagicMock()
                reply = connection.getresponse.return_value.__enter__.return_value
                reply.status = status
                with patch.object(client, "resolve_pinned_endpoint", return_value=self.target()), patch.object(
                    client, "_connection_for", return_value=connection,
                ), patch.object(client, "Timer") as timer, patch.object(client, "host_header", return_value="clock.example.test"):
                    with self.assertRaisesRegex(PermissionError, "clock not shared or unsupported"):
                        client._read_clock(self.origin, {})
                reply.read.assert_not_called()
                timer.return_value.cancel.assert_called_once()
                connection.close.assert_called_once()

    def test_endpoint_validation_is_not_a_transport_failure(self):
        with patch.object(client, "resolve_pinned_endpoint", side_effect=ValueError("invalid target")), patch.object(
            client, "_connection_for",
        ) as factory:
            with self.assertRaisesRegex(ValueError, "invalid target"):
                client._read_clock(self.origin, {})
        factory.assert_not_called()

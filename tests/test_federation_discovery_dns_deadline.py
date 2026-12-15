"""Direct discovery uses bounded DNS without weakening target validation."""
import http.client
import socket
import threading
import unittest
from unittest.mock import patch

from app import federation_discovery_endpoint as endpoint


def dns_row(address):
    return (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 443))


class FederationDiscoveryDNSDeadlineTests(unittest.TestCase):
    def test_slow_dns_aborts_before_opening_connection(self):
        release = threading.Event()
        finished = threading.Event()

        def resolve(*args, **kwargs):
            try:
                release.wait(2)
                return [dns_row("8.8.8.8")]
            finally:
                finished.set()

        with patch.object(endpoint.socket, "getaddrinfo", side_effect=resolve), patch.object(
            endpoint, "_connection_for",
        ) as connect:
            connect.return_value.getresponse.return_value.status = 200
            connect.return_value.getresponse.return_value.read.return_value = b"{}"
            try:
                with self.assertRaisesRegex(TimeoutError, "DNS resolution timed out"):
                    endpoint.fetch_discovery_profile(
                        "https://peer.example.test", timeout=0.1, allow_private=False, allow_loopback=False,
                    )
                connect.assert_not_called()
            finally:
                release.set()
                self.assertTrue(finished.wait(3))

    def test_successful_dns_pins_connection_to_validated_address(self):
        with patch.object(endpoint.socket, "getaddrinfo", return_value=[dns_row("8.8.8.8")]) as dns, patch.object(
            endpoint, "_connection_for",
        ) as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.headers = http.client.HTTPMessage()
            response.getheader.return_value = None
            response.length = None
            response.read.return_value = b'{"peer_id":"synthetic"}'
            result = endpoint.fetch_discovery_profile(
                "https://peer.example.test", timeout=2, allow_private=False, allow_loopback=False,
            )
        self.assertEqual({"peer_id": "synthetic"}, result)
        dns.assert_called_once_with("peer.example.test", 443, type=socket.SOCK_STREAM)
        connect.assert_called_once_with("https", "8.8.8.8", 443, "peer.example.test", 2)
        connect.return_value.close.assert_called_once()

    def test_any_forbidden_dns_answer_prevents_connection(self):
        answers = [dns_row("8.8.8.8"), dns_row("169.254.169.254")]
        with patch.object(endpoint.socket, "getaddrinfo", return_value=answers), patch.object(
            endpoint, "_connection_for",
        ) as connect:
            with self.assertRaisesRegex(ValueError, "forbidden network address"):
                endpoint.fetch_discovery_profile(
                    "https://peer.example.test", timeout=2, allow_private=True, allow_loopback=False,
                )
        connect.assert_not_called()

    def test_worker_creation_failure_releases_slot_and_reports_local_error(self):
        answers = [dns_row("8.8.8.8")]
        for owner, attribute in ((threading, "Thread"), (threading.Thread, "start")):
            with self.subTest(stage=attribute), patch.object(
                endpoint, "_DNS_LOOKUP_SLOTS", threading.BoundedSemaphore(1),
            ), patch.object(endpoint.socket, "getaddrinfo", return_value=answers) as dns:
                with patch.object(owner, attribute, side_effect=RuntimeError("cannot start worker")):
                    with self.assertRaisesRegex(ValueError, "DNS resolver worker unavailable"):
                        endpoint._getaddrinfo_bounded("peer.example.test", 443, 1)
                dns.assert_not_called()
                self.assertEqual(answers, endpoint._getaddrinfo_bounded("peer.example.test", 443, 1))
                dns.assert_called_once_with("peer.example.test", 443, type=socket.SOCK_STREAM)

    def test_capacity_exhaustion_does_not_downgrade_when_slot_becomes_free(self):
        slots = threading.BoundedSemaphore(1)
        self.assertTrue(slots.acquire(blocking=False))
        acquire = slots.acquire

        def release_after_rejection(*args, **kwargs):
            acquired = acquire(*args, **kwargs)
            if not acquired:
                # Simulate another resolver finishing immediately after rejection.
                slots.release()
            return acquired

        with patch.object(endpoint, "_DNS_LOOKUP_SLOTS", slots), patch.object(
            slots, "acquire", side_effect=release_after_rejection,
        ) as attempts, patch.object(
            endpoint.socket, "getaddrinfo", return_value=[dns_row("8.8.8.8")],
        ) as dns, patch.object(endpoint, "_connection_for") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.headers = http.client.HTTPMessage()
            response.getheader.return_value = None
            response.length = None
            response.read.return_value = b'{"peer_id":"synthetic"}'
            with self.assertRaisesRegex(TimeoutError, "DNS lookup capacity exhausted"):
                endpoint.fetch_discovery_profile_auto(
                    "peer.example.test", timeout=2, allow_private=False, allow_loopback=False,
                )
            attempts.assert_called_once_with(blocking=False)
            dns.assert_not_called()
            connect.assert_not_called()
            # A new user request can still recover on HTTPS after capacity frees.
            result = endpoint.fetch_discovery_profile_auto(
                "peer.example.test", timeout=2, allow_private=False, allow_loopback=False,
            )
            self.assertEqual("https://peer.example.test", result["base_url"])
            dns.assert_called_once_with("peer.example.test", 443, type=socket.SOCK_STREAM)
            connect.assert_called_once_with("https", "8.8.8.8", 443, "peer.example.test", 2)

    def test_dns_deadline_does_not_trigger_http_fallback(self):
        release = threading.Event()
        finished = threading.Event()

        def resolve(host, port, **kwargs):
            if port == 443:
                try:
                    release.wait(5)
                finally:
                    finished.set()
            return [dns_row("8.8.8.8")]

        with patch.object(endpoint.socket, "getaddrinfo", side_effect=resolve) as dns, patch.object(
            endpoint, "_connection_for",
        ) as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.headers = http.client.HTTPMessage()
            response.getheader.return_value = None
            response.length = None
            response.read.return_value = b'{"peer_id":"synthetic"}'
            try:
                with self.assertRaisesRegex(TimeoutError, "DNS resolution timed out"):
                    endpoint.fetch_discovery_profile_auto(
                        "peer.example.test", timeout=0.1, allow_private=False, allow_loopback=False,
                    )
                dns.assert_called_once_with("peer.example.test", 443, type=socket.SOCK_STREAM)
                connect.assert_not_called()
            finally:
                release.set()
                self.assertTrue(finished.wait(3))
            result = endpoint.fetch_discovery_profile_auto(
                "peer.example.test", timeout=1, allow_private=False, allow_loopback=False,
            )
            self.assertEqual("https://peer.example.test", result["base_url"])
            connect.assert_called_once_with("https", "8.8.8.8", 443, "peer.example.test", 1)

    def test_connection_timeout_still_allows_transport_fallback(self):
        with patch.object(endpoint, "_connection_for") as connect:
            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.headers = http.client.HTTPMessage()
            response.getheader.return_value = None
            response.length = None
            response.read.return_value = b'{"peer_id":"synthetic"}'
            connect.side_effect = [TimeoutError("synthetic TCP timeout"), connect.return_value]
            result = endpoint.fetch_discovery_profile_auto(
                "8.8.8.8", timeout=1, allow_private=False, allow_loopback=False,
            )
        self.assertEqual("http://8.8.8.8", result["base_url"])
        self.assertEqual(
            [("https", "8.8.8.8", 443, "8.8.8.8", 1), ("http", "8.8.8.8", 80, "8.8.8.8", 1)],
            [call.args for call in connect.call_args_list],
        )

    def test_resolver_os_errors_do_not_trigger_transport_fallback(self):
        for error, expected, message in (
            (OSError("synthetic resolver failure"), ValueError, "cannot be resolved"),
            (socket.gaierror("synthetic DNS failure"), ValueError, "cannot be resolved"),
            (TimeoutError("synthetic resolver timeout"), TimeoutError, "DNS resolution timed out"),
        ):
            with self.subTest(error=type(error).__name__), patch.object(
                endpoint.socket, "getaddrinfo", side_effect=[error, [dns_row("8.8.8.8")]],
            ) as dns, patch.object(endpoint, "_connection_for") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.headers = http.client.HTTPMessage()
                response.getheader.return_value = None
                response.length = None
                response.read.return_value = b'{"peer_id":"synthetic"}'
                with self.assertRaisesRegex(expected, message):
                    endpoint.fetch_discovery_profile_auto(
                        "peer.example.test", timeout=1, allow_private=False, allow_loopback=False,
                    )
                dns.assert_called_once_with("peer.example.test", 443, type=socket.SOCK_STREAM)
                connect.assert_not_called()
                result = endpoint.fetch_discovery_profile_auto(
                    "peer.example.test", timeout=1, allow_private=False, allow_loopback=False,
                )
                self.assertEqual("https://peer.example.test", result["base_url"])
                connect.assert_called_once_with("https", "8.8.8.8", 443, "peer.example.test", 1)

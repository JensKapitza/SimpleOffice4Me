"""Malformed peer JSON must stay within the discovery error contract."""
import http.client
import socket
import unittest
from unittest.mock import patch

from app import federation_discovery_endpoint as endpoint


class FederationDiscoveryJSONLimitsTests(unittest.TestCase):
    def _fetch(self, body):
        client, server = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(server.close)
        client.settimeout(2)
        server.settimeout(2)
        server.sendall(
            b"HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: "
            + str(len(body)).encode("ascii") + b"\r\n\r\n" + body
        )
        server.shutdown(socket.SHUT_WR)
        connection = http.client.HTTPConnection("127.0.0.1", timeout=2)
        self.addCleanup(connection.close)
        connection.sock = client
        try:
            with patch.object(endpoint, "_connection_for", return_value=connection):
                return endpoint.fetch_discovery_profile(
                    "http://127.0.0.1", timeout=2, allow_private=False, allow_loopback=True,
                )
        finally:
            self.assertEqual(-1, client.fileno())

    def test_excessive_json_nesting_is_a_controlled_discovery_error(self):
        depth = 64
        body = b'{"nested":' + b"[" * depth + b"0" + b"]" * depth + b"}"
        with self.assertRaisesRegex(ValueError, "peer discovery response is nested too deeply"):
            self._fetch(body)

    def test_maximum_allowed_depth_remains_supported(self):
        depth = 63
        body = b'{"nested":' + b"[" * depth + b"0" + b"]" * depth + b"}"
        value = self._fetch(body)["nested"]
        for _ in range(depth):
            self.assertEqual(1, len(value))
            value = value[0]
        self.assertEqual(0, value)

    def test_normal_nested_profile_remains_supported(self):
        self.assertEqual({"capabilities": {"versions": [1, 2]}},
                         self._fetch(b'{"capabilities":{"versions":[1,2]}}'))

    def test_invalid_json_remains_a_controlled_discovery_error(self):
        with self.assertRaisesRegex(ValueError, "peer discovery response is not valid JSON"):
            self._fetch(b'{"peer_id":')

    def test_parser_recursion_error_is_normalized(self):
        with patch.object(endpoint.json, "loads", side_effect=RecursionError):
            with self.assertRaisesRegex(ValueError, "peer discovery response is not valid JSON"):
                self._fetch(b'{"peer_id":"synthetic"}')

    def test_unpaired_surrogates_are_rejected_before_profile_persistence(self):
        for body in (
            br'{"label":"\ud800"}',
            br'{"capabilities":{"\udfff":true}}',
            br'{"capabilities":{"values":["\ud800x"]}}',
        ):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, "peer discovery response contains invalid Unicode"):
                    self._fetch(body)

    def test_valid_unicode_and_surrogate_pairs_remain_supported(self):
        self.assertEqual(
            {"label": "\u00e4\U0001f600", "capabilities": {"\U0001f680": ["\u65e5"]}},
            self._fetch(br'{"label":"\u00e4\ud83d\ude00","capabilities":{"\ud83d\ude80":["\u65e5"]}}'),
        )

    def test_duplicate_profile_fields_are_rejected(self):
        for body in (
            b'{"peer_id":"first","peer_id":"second"}',
            br'{"capabilities":{"x":1,"\u0078":2}}',
            b'{"capabilities":{"x":1,"x":1}}',
        ):
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, "peer discovery response is not valid JSON"):
                    self._fetch(body)

    def test_nonfinite_numbers_are_rejected(self):
        for number in (b"NaN", b"Infinity", b"-Infinity", b"1e9999", b"-1e9999"):
            with self.subTest(number=number):
                with self.assertRaisesRegex(ValueError, "peer discovery response contains a non-finite number"):
                    self._fetch(b'{"capabilities":{"values":[' + number + b']}}')

    def test_finite_numbers_and_repeated_keys_in_separate_objects_are_supported(self):
        self.assertEqual(
            {"capabilities": [{"value": 1.25}, {"value": -1e20}, {"value": 0}]},
            self._fetch(b'{"capabilities":[{"value":1.25},{"value":-1e20},{"value":0}]}'),
        )

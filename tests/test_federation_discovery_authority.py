"""Reject malformed peer addresses instead of silently changing the destination."""
import unittest

from app.federation_discovery_endpoint import normalize_endpoint


class FederationDiscoveryAuthorityTests(unittest.TestCase):
    def test_rejects_malformed_authority(self):
        for value in (
            "https://[::1]unexpected",
            "[2001:db8::1]unexpected:8080",
            "https://[v1.example]",
            "https://@peer.example",
            "https://:@peer.example",
            "https://peer.example:",
            "https://[::1]:",
            "https://peer.\nexample",
            "peer.\texample",
            "https://peer.example/office\rpath",
            "https:// peer.example",
            "https://peer.example :8443",
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_endpoint(value)

    def test_valid_authorities_keep_existing_normalization(self):
        for value, expected in (
            ("  Peer.Example.  ", "https://peer.example"),
            ("https://[2001:0db8::1]:8443/office", "https://[2001:db8::1]:8443/office"),
            ("[::1]", "https://[::1]"),
            ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
            ("https://m\u00fcnchen.example", "https://xn--mnchen-3ya.example"),
        ):
            with self.subTest(value=value):
                self.assertEqual(normalize_endpoint(value), expected)

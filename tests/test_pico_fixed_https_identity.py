"""Regression tests for the fixed HTTPS endpoint's hostname identity."""

import ssl
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from pico_fixed_https import Target, perform, tls_client_context
finally:
    sys.path.pop(0)


class FixedHttpsIdentityTests(unittest.TestCase):
    @staticmethod
    def runtime(factory):
        return SimpleNamespace(create_default_context=factory, TLSVersion=ssl.TLSVersion,
                               CERT_REQUIRED=ssl.CERT_REQUIRED)

    def test_hostname_verification_is_explicitly_enabled(self):
        context = SimpleNamespace(minimum_version=None, verify_mode=None, check_hostname=False)
        self.assertIs(context, tls_client_context(self.runtime(lambda: context)))
        self.assertIs(context.check_hostname, True)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

    def test_unsupported_hostname_policy_cannot_open_a_socket(self):
        class IgnoredHostnamePolicy:
            minimum_version = None
            verify_mode = None

            @property
            def check_hostname(self):
                return False

            @check_hostname.setter
            def check_hostname(self, value):
                pass

        target = Target("127.0.0.1", "fixture.test", 443, "/action", "POST", b"fixture-ca-bytes")
        for context in (SimpleNamespace(minimum_version=None, verify_mode=None), IgnoredHostnamePolicy()):
            with self.subTest(context=type(context).__name__):
                runtime = self.runtime(lambda: context)
                self.assertIsNone(tls_client_context(runtime))
                sockets = Mock(AF_INET=2, SOCK_STREAM=1)
                result = perform(target, clock_ready=True, monotonic_ms=lambda: 0,
                                 ticks_diff=lambda a, b: a - b, socket_module=sockets, ssl_module=runtime)
                self.assertEqual(result, "not_sent")
                sockets.socket.assert_not_called()

    def test_standard_client_retains_all_three_checks(self):
        context = tls_client_context(ssl)
        self.assertIsNotNone(context)
        self.assertIs(context.check_hostname, True)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_2)

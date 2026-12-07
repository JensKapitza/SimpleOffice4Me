import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from network_boot import main as start_network_shortcuts
    from network_shortcuts import NetworkShortcuts
    from pico_fixed_https import Target, perform, tls_client_context
    from tls_preflight import report as preflight_report
finally:
    sys.path.pop(0)


class FixedHttpsBootTests(unittest.TestCase):
    def test_unsupported_runtime_stops_before_gpio_or_wlan(self):
        machine = SimpleNamespace(Pin=Mock())
        network = SimpleNamespace(WLAN=Mock())
        profile = SimpleNamespace(BUTTONS=(2, 3), BINDINGS={}, HOLD_MS=500, MIN_UTC_DAY=(2026, 1, 1),
                                  STATUS_LED="LED", WIFI_SSID="synthetic", WIFI_PASSWORD="fixture-only")
        micro_time = SimpleNamespace(gmtime=time.gmtime, sleep_ms=Mock(), ticks_ms=Mock(), ticks_diff=Mock())
        unsupported = SimpleNamespace(create_default_context=object)
        with patch.dict(sys.modules, machine=machine, network=network, network_profile=profile,
                        time=micro_time, ssl=unsupported):
            with self.assertRaisesRegex(RuntimeError, r"TLS 1.2.*USB/UART"):
                start_network_shortcuts()
        machine.Pin.assert_not_called()
        network.WLAN.assert_not_called()

    def test_qualified_rp2_binding_has_no_generic_tls_fallback(self):
        def runtime(board="RPI_PICO_W", version=(1, 29, 0, ""), platform="rp2"):
            return SimpleNamespace(platform=platform, implementation=SimpleNamespace(
                _build=board, version=version, name="micropython"))

        suites = (
            "TLS-ECDHE-ECDSA-WITH-AES-128-GCM-SHA256",
            "TLS-ECDHE-RSA-WITH-AES-128-GCM-SHA256",
        )
        context = SimpleNamespace(verify_mode=0, get_ciphers=Mock(return_value=suites), set_ciphers=Mock())
        native = SimpleNamespace(__name__="tls", MBEDTLS_VERSION="Mbed TLS 3.6.6",
                                 SSLContext=Mock(return_value=context), PROTOCOL_TLS_CLIENT=1, CERT_REQUIRED=2)
        normal = SimpleNamespace(create_default_context=Mock(side_effect=TypeError))
        for board in ("RPI_PICO_W", "RPI_PICO2_W"):
            self.assertIs(context, tls_client_context(normal, runtime=runtime(board), native_tls=native))
            self.assertEqual(native.CERT_REQUIRED, context.verify_mode)
            context.set_ciphers.assert_called_with(suites)
        for unsupported in (runtime("RPI_PICO"), runtime("RPI_PICO_W-custom"), runtime(version=(1, 30, 0, ""))):
            self.assertIsNone(tls_client_context(normal, runtime=unsupported, native_tls=native))
        self.assertIsNone(tls_client_context(normal, runtime=runtime(), native_tls=None))
        native.MBEDTLS_VERSION = "different backend"
        self.assertIsNone(tls_client_context(normal, runtime=runtime(), native_tls=native))
        native.MBEDTLS_VERSION = "Mbed TLS 3.6.6"
        context.get_ciphers.return_value = suites[:1]
        self.assertIsNone(tls_client_context(normal, runtime=runtime(), native_tls=native))
        normal.create_default_context.assert_not_called()

    def test_preflight_never_labels_desktop_as_ready_or_reads_profile(self):
        for platform, board in (("linux", "standard"), ("rp2", "RPI_PICO2_W-RISCV")):
            runtime = SimpleNamespace(platform=platform, implementation=SimpleNamespace(
                _build=board, version=(1, 29, 0, ""), name="micropython"))
            native = SimpleNamespace(__name__="tls", MBEDTLS_VERSION="Mbed TLS 3.6.6", SSLContext=Mock())
            with patch.dict(sys.modules, network=None, machine=None, network_profile=None):
                details = preflight_report(runtime, ssl, native)
            self.assertEqual(board, details["board"])
            self.assertFalse(details["direct_https_context"])
            native.SSLContext.assert_not_called()

    def test_runtime_must_retain_configured_policy(self):
        class ReadonlyContext:
            verify_mode = 0

            @property
            def minimum_version(self):
                return -2

            @minimum_version.setter
            def minimum_version(self, value):
                pass

        runtime = SimpleNamespace(create_default_context=ReadonlyContext,
                                  TLSVersion=ssl.TLSVersion, CERT_REQUIRED=ssl.CERT_REQUIRED)
        self.assertIsNone(tls_client_context(runtime))


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL required for local TLS fixture")
class FixedHttpsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name)
        cls.cert, cls.key = root / "cert.pem", root / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
             "-keyout", str(cls.key), "-out", str(cls.cert), "-subj", "/CN=pico-fixture.test",
             "-addext", "subjectAltName=DNS:pico-fixture.test"],
            check=True, capture_output=True,
        )
        cls.der = ssl.PEM_cert_to_DER_cert(cls.cert.read_text())

    @contextmanager
    def sink(self):
        seen = []

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return None

            def do_POST(self):
                seen.append((self.path, self.headers.get("Authorization", "")))
                if self.path == "/redirect":
                    self.send_response(307)
                    self.send_header("Location", "/other")
                    self.end_headers()
                elif self.path == "/accepted":
                    self.send_response(204)
                    self.end_headers()
                # /lost intentionally receives and closes before replying.

        server = HTTPServer(("127.0.0.1", 0), Receiver)
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.cert, self.key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        try:
            yield server.server_port, seen
        finally:
            server.shutdown()
            worker.join(timeout=3)
            server.server_close()

    def call(self, port, path, *, name="pico-fixture.test", clock=True):
        target = Target("127.0.0.1", name, port, path, "POST", self.der, "fixture-local-token")
        return perform(
            target, clock_ready=clock, monotonic_ms=lambda: time.monotonic_ns() // 1_000_000,
            ticks_diff=lambda left, right: left - right, socket_module=socket, ssl_module=ssl,
        )

    def test_one_verified_post_to_fixed_origin(self):
        with self.sink() as (port, seen):
            self.assertEqual("accepted", self.call(port, "/accepted"))
            self.assertEqual([("/accepted", "Bearer fixture-local-token")], seen)

    def test_redirect_and_uncertain_write_never_try_again(self):
        with self.sink() as (port, seen):
            self.assertEqual("redirect_not_followed", self.call(port, "/redirect"))
            self.assertEqual("result_unknown", self.call(port, "/lost"))
            self.assertEqual(["/redirect", "/lost"], [row[0] for row in seen])

    def test_name_and_clock_must_be_verified_before_sending(self):
        with self.sink() as (port, seen):
            self.assertEqual("not_sent", self.call(port, "/accepted", name="different.test"))
            self.assertEqual("clock_unverified", self.call(port, "/accepted", clock=False))
            self.assertEqual([], seen)

    def test_client_context_sets_tls12_minimum(self):
        contexts = []

        class RecordingSSL:
            TLSVersion = ssl.TLSVersion
            PROTOCOL_TLS_CLIENT = ssl.PROTOCOL_TLS_CLIENT
            CERT_REQUIRED = ssl.CERT_REQUIRED

            @staticmethod
            def SSLContext(protocol):
                context = ssl.SSLContext(protocol)
                contexts.append(context)
                return context

            @staticmethod
            def create_default_context():
                context = ssl.create_default_context()
                contexts.append(context)
                return context

        with self.sink() as (port, seen):
            target = Target("127.0.0.1", "pico-fixture.test", port, "/accepted", "POST", self.der)
            result = perform(
                target, clock_ready=True, monotonic_ms=lambda: time.monotonic_ns() // 1_000_000,
                ticks_diff=lambda left, right: left - right,
                socket_module=socket, ssl_module=RecordingSSL,
            )
        self.assertEqual("accepted", result)
        self.assertEqual(ssl.TLSVersion.TLSv1_2, contexts[0].minimum_version)
        self.assertEqual([("/accepted", "")], seen)

    def test_client_fails_closed_when_runtime_cannot_set_tls_floor(self):
        class NoVersionSelector:
            CERT_REQUIRED = ssl.CERT_REQUIRED

            @staticmethod
            def create_default_context():
                return ssl.create_default_context()

        class NoConnectSocket:
            connected = False

            def settimeout(self, _timeout):
                return None

            def connect(self, _target):
                self.connected = True

            def close(self):
                return None

        raw = NoConnectSocket()

        class SocketModule:
            AF_INET = socket.AF_INET

            @staticmethod
            def socket(_family, _kind=socket.SOCK_STREAM):
                return raw

        target = Target("127.0.0.1", "pico-fixture.test", 443, "/accepted", "POST", self.der)
        result = perform(
            target, clock_ready=True, monotonic_ms=lambda: 0, ticks_diff=lambda a, b: a - b,
            socket_module=SocketModule, ssl_module=NoVersionSelector,
        )
        self.assertEqual("not_sent", result)
        self.assertFalse(raw.connected)

    def test_invalid_profile_is_rejected(self):
        for path in ("https://invalid.test/", "/foo/../bar", "/foo?bar", "/a%0d", "//elsewhere"):
            with self.assertRaises(ValueError):
                Target("127.0.0.1", "pico-fixture.test", 443, path, "POST", self.der)
        with self.assertRaises(ValueError):
            Target("127.0.0.1", "pico-fixture.test", 443, "/", "POST", self.der, "token\r\nFake: header")


    def test_armed_key_produces_exactly_one_tls_request(self):
        with self.sink() as (port, seen):
            target = Target("127.0.0.1", "pico-fixture.test", port, "/accepted", "POST", self.der)
            station = NetworkShortcuts(2, {2: target}, lambda a, b: a - b, lambda: True,
                                       lambda configured: perform(
                                           configured, clock_ready=True,
                                           monotonic_ms=lambda: time.monotonic_ns() // 1_000_000,
                                           ticks_diff=lambda a, b: a - b, socket_module=socket, ssl_module=ssl,
                                       ))
            for t, keys in ((0, (False, False)), (30, (False, False)), (100, (True, False))):
                station.sample(keys, t)
            self.assertEqual("armed", station.sample((True, False), 2200))
            station.sample((False, False), 2300)
            station.sample((False, False), 2330)
            station.sample((False, True), 2600)
            self.assertEqual("accepted", station.sample((False, True), 2630))
            for t, keys in ((2700, (False, False)), (2740, (False, False)), (2780, (False, True)), (2820, (False, True))):
                station.sample(keys, t)
            self.assertEqual([("/accepted", "")], seen)

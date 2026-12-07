from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import socket
import ssl
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.fritzbox_contacts import probe_router_certificate
from app.fritzbox_transport import _PinnedHTTPSConnection


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.request_count += 1
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"router-local-test")

    def log_message(self, _format, *_args):
        return


class _Server(ThreadingHTTPServer):
    def handle_error(self, _request, _client_address):
        return


class FritzBoxTlsPinningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.request_count = 0
        self.cert_path = Path(self.temp.name) / "router.pem"
        self.key_path = Path(self.temp.name) / "router-key.pem"
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fritz.box")])
        now = datetime.now(timezone.utc)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject).issuer_name(issuer).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("fritz.box")]), critical=False)
            .sign(key, hashes.SHA256())
        )
        self.valid_from = certificate.not_valid_before_utc
        self.valid_until = certificate.not_valid_after_utc
        self.der = certificate.public_bytes(serialization.Encoding.DER)
        self.cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        self.key_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ))
        server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_context.minimum_version = ssl.TLSVersion.TLSv1_2
        server_context.maximum_version = ssl.TLSVersion.TLSv1_2
        server_context.load_cert_chain(str(self.cert_path), str(self.key_path))
        self.server.socket = server_context.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def _client(self, pin):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        return _PinnedHTTPSConnection(
            "fritz.box", port=self.server.server_port, connect_host="127.0.0.1",
            expected_fingerprint=pin, context=context, timeout=2,
        )

    def test_self_signed_router_certificate_is_pinned_before_http_is_sent(self):
        fingerprint = sha256(self.der).hexdigest()
        accepted = self._client(fingerprint)
        accepted.request("GET", "/tr64desc.xml")
        response = accepted.getresponse()
        self.assertEqual(200, response.status)
        self.assertEqual(b"router-local-test", response.read())
        accepted.close()
        self.assertEqual(1, self.server.request_count)

        rejected = self._client("0" * 64)
        with self.assertRaises(ssl.SSLCertVerificationError):
            rejected.request("GET", "/tr64desc.xml")
        rejected.close()
        self.assertEqual(1, self.server.request_count)

    def test_pinned_certificate_outside_validity_period_does_not_send_http(self):
        for observed in (self.valid_from - timedelta(seconds=1), self.valid_until + timedelta(seconds=1)):
            with self.subTest(observed=observed), patch("app.fritzbox_transport.datetime") as clock:
                clock.now.return_value = observed
                client = self._client(sha256(self.der).hexdigest())
                try:
                    with self.assertRaisesRegex(ssl.SSLCertVerificationError, "validity period"):
                        client.request("GET", "/tr64desc.xml")
                finally:
                    client.close()
        self.assertEqual(0, self.server.request_count)

    def test_certificate_inspection_reads_real_peer_metadata_without_http(self):
        address = ipaddress.ip_address("127.0.0.1")
        real_connect = socket.create_connection

        def connect(_address, timeout=None):
            return real_connect(("127.0.0.1", self.server.server_port), timeout=timeout)

        protocols = []
        wrap_socket = ssl.SSLContext.wrap_socket

        def observe_tls(context, *args, **kwargs):
            if not kwargs.get("server_side"):
                self.assertEqual(ssl.TLSVersion.TLSv1_2, context.minimum_version)
            connection = wrap_socket(context, *args, **kwargs)
            if not kwargs.get("server_side"):
                protocols.append(connection.version())
            return connection

        with patch("app.fritzbox_contacts._router_addresses", return_value=[address]), \
                patch("app.fritzbox_contacts.socket.create_connection", side_effect=connect), \
                patch.object(ssl.SSLContext, "wrap_socket", autospec=True, side_effect=observe_tls):
            details = probe_router_certificate(f"https://fritz.box:{self.server.server_port}")
        self.assertEqual(["TLSv1.2"], protocols)
        self.assertEqual(sha256(self.der).hexdigest(), details["fingerprint"])
        self.assertIn("fritz.box", details["subject"])
        self.assertTrue(details["expires"])
        self.assertEqual(0, self.server.request_count)

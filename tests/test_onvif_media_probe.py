from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import runpy
import socket
import ssl
import subprocess
import tempfile
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

probe = runpy.run_path(str(Path(__file__).resolve().parents[1] / "app" / "onvif_media_probe.py"))
trust = runpy.run_path(str(Path(__file__).resolve().parents[1] / "app" / "onvif_probe_trust.py"))
camera_context = trust["camera_context"]
ProbeError, get_profiles, parse_profiles = (probe[name] for name in ("ProbeError", "get_profiles", "parse_profiles"))
REPLY = (f'<s:Envelope xmlns:s="{probe["SOAP"]}" xmlns:m="{probe["MEDIA"]}" xmlns:t="{probe["SCHEMA"]}">'
         '<s:Body><m:GetProfilesResponse><m:Profiles token="low"><t:Name>Flur</t:Name>'
         '<t:VideoEncoderConfiguration><t:Encoding>H264</t:Encoding>'
         '<t:Resolution><t:Width>640</t:Width><t:Height>360</t:Height></t:Resolution>'
         '<t:RateControl><t:FrameRateLimit>15</t:FrameRateLimit></t:RateControl></t:VideoEncoderConfiguration>'
         '</m:Profiles></m:GetProfilesResponse></s:Body></s:Envelope>').encode()


class CameraHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.requests.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(self.server.code)
        self.send_header("Location", "https://127.0.0.1:1/other-unit")
        self.send_header("Content-Length", str(getattr(self.server, "declared_length", len(REPLY))))
        self.end_headers()
        if getattr(self.server, "drip", False):
            for offset in range(0, len(REPLY), 16):
                try:
                    self.wfile.write(REPLY[offset:offset + 16])
                    self.wfile.flush()
                except OSError:
                    break
                sleep(0.06)
        else:
            self.wfile.write(REPLY)


class OnvifMediaProbeTest(unittest.TestCase):
    def test_rejects_ambiguous_soap_body_and_operation(self):
        cases = {
            "second body": REPLY.replace(b"</s:Envelope>", b"<s:Body/></s:Envelope>"),
            "second response": REPLY.replace(b"</s:Body>", b"<m:GetProfilesResponse/></s:Body>"),
            "fault before response": REPLY.replace(b"<s:Body>", b"<s:Body><s:Fault/>"),
            "fault after response": REPLY.replace(b"</s:Body>", b"<s:Fault/></s:Body>"),
            "other operation": REPLY.replace(b"</s:Body>", b"<m:GetStreamUriResponse/></s:Body>"),
        }
        for name, reply in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(ProbeError) as invalid:
                    parse_profiles(reply)
                self.assertEqual("response", invalid.exception.reason)

    def test_accepts_single_soap_response_with_header_or_no_profiles(self):
        with_header = REPLY.replace(b"<s:Body>", b"<s:Header/><s:Body>")
        self.assertEqual(parse_profiles(REPLY), parse_profiles(with_header))
        empty = REPLY[:REPLY.index(b"<m:Profiles")] + b"</m:GetProfilesResponse></s:Body></s:Envelope>"
        self.assertEqual([], parse_profiles(empty))

    def test_bad_optional_video_values_are_ignored_without_losing_the_profile(self):
        for bad_resolution, bad_rate in ((b"99999", b"2.5"), (b"-1", b"241"), (b"0", b"no")):
            with self.subTest(resolution=bad_resolution, rate=bad_rate):
                reply = REPLY.replace(b"640", bad_resolution).replace(b">15<", b">" + bad_rate + b"<")
                self.assertEqual([{"token": "low", "name": "Flur", "video_encoding": "H264"}],
                                 parse_profiles(reply))

    def test_exact_onvif_exchange_over_real_local_tls(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "ec",
                            "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
                            "-subj", "/CN=camera.example.test", "-addext", "subjectAltName=DNS:camera.example.test",
                            "-out", str(cert), "-keyout", str(key)], check=True, capture_output=True)
            server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_tls.minimum_version = ssl.TLSVersion.TLSv1_3
            server_tls.load_cert_chain(cert, key)
            client_tls = camera_context(cert)
            self.assertTrue(client_tls.check_hostname)
            self.assertEqual(ssl.CERT_REQUIRED, client_tls.verify_mode)
            self.assertEqual(ssl.TLSVersion.TLSv1_2, client_tls.minimum_version)
            preloaded = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).cert_store_stats()["x509"]
            self.assertEqual(preloaded + 1, client_tls.cert_store_stats()["x509"])
            with patch.object(socket, "create_connection") as network:
                with self.assertRaises((ValueError, OSError)):
                    camera_context(key)
                for bad in (Path("relative.pem"), Path(tmp), Path(tmp) / "missing.pem"):
                    with self.subTest(path=bad), self.assertRaises((ValueError, OSError)):
                        camera_context(bad)
                network.assert_not_called()
            with HTTPServer(("127.0.0.1", 0), CameraHandler) as server:
                server.socket = server_tls.wrap_socket(server.socket, server_side=True)
                server.requests, server.code = [], 200
                worker = Thread(target=server.serve_forever)
                worker.start()

                direct_connect = socket.create_connection

                def connect(target, *args, **kwargs):
                    self.assertEqual(("192.168.1.10", 443), target)
                    return direct_connect(("127.0.0.1", server.server_port), *args, **kwargs)

                try:
                    with patch.object(socket, "create_connection", connect):
                        with self.assertRaisesRegex(ProbeError, "camera certificate") as cert_error:
                            get_profiles("192.168.1.10", 443, context=client_tls)
                        self.assertEqual("certificate", cert_error.exception.reason)
                        with self.assertRaises(ProbeError) as untrusted:
                            get_profiles("192.168.1.10", 443, tls_name="camera.example.test")
                        self.assertEqual("certificate", untrusted.exception.reason)
                        self.assertEqual([], server.requests)
                        kwargs = {"context": client_tls, "tls_name": "camera.example.test"}
                        self.assertEqual([{"token": "low", "name": "Flur", "video_encoding": "H264",
                                           "video_width": 640, "video_height": 360, "frame_rate_limit": 15}],
                                         get_profiles("192.168.1.10", 443, **kwargs))
                        for declared_length, message in ((len(REPLY) + 1, "incomplete"),
                                                         (probe["MAX_BODY"] + 1, "too large")):
                            with self.subTest(declared_length=declared_length):
                                server.declared_length = declared_length
                                with self.assertRaisesRegex(ProbeError, message) as invalid:
                                    get_profiles("192.168.1.10", 443, **kwargs)
                                self.assertEqual("response", invalid.exception.reason)
                        del server.declared_length
                        server.code = 302
                        with self.assertRaises(ProbeError) as redirect:
                            get_profiles("192.168.1.10", 443, **kwargs)
                        self.assertEqual("service", redirect.exception.reason)
                        server.code = 401
                        with self.assertRaisesRegex(ProbeError, "credentials required") as credentials:
                            get_profiles("192.168.1.10", 443, **kwargs)
                        self.assertEqual("credentials", credentials.exception.reason)
                        server.code, server.drip = 200, True
                        started = monotonic()
                        with self.assertRaisesRegex(ProbeError, "timed out") as deadline:
                            get_profiles("192.168.1.10", 443, _timeout=0.25, **kwargs)
                        self.assertEqual("timeout", deadline.exception.reason)
                        self.assertLess(monotonic() - started, 0.8)
                finally:
                    server.shutdown()
                    worker.join(timeout=3)
                self.assertEqual([("/onvif/media_service", probe["REQUEST"])] * 6, server.requests)

    def test_rejects_non_media_and_out_of_contract_targets(self):
        for raw in (b"<html />", b"<!DOCTYPE x><x/>", b"x" * (probe["MAX_BODY"] + 1)):
            with self.assertRaises(ProbeError):
                parse_profiles(raw)
        for address in ("127.0.0.1", "8.8.8.8", "169.254.169.254"):
            with self.assertRaises(ProbeError):
                get_profiles(address, 443)

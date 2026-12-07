import http.client
import http.server
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.parse import parse_qs
from pathlib import Path
from unittest.mock import Mock, patch

from app.fritz_lamp_contract import list_actuators, reported_off_countdown, switch_actuator
from app.fritz_lamp_tls import (
    DispatchCancelled, GatewayCertificateError, GatewayError, GatewayLoginDenied, GatewaySessionRejected, LampGateway,
    _StrictChunkedResponse,
)
from tests.test_fritz_lamp_contract import BULB, PATH, UID


SID = "abcd000000000001"
LOGIN = "/login_sid.lua?version=2"
CHALLENGE = "2$10000$5A1711$2000$5A1722"
RESPONSE = "5A1722$1798a1672bca7c6463d6b245f82b53703b0f50813401b03e4045a5861e689adb"


class TestChunkFraming(unittest.TestCase):
    def read_response(self, body, limit):
        class FixtureSocket:
            def makefile(self, *_args, **_kwargs):
                return io.BytesIO(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n" + body)

        with _StrictChunkedResponse(FixtureSocket()) as response:
            response.begin()
            return response.read(limit)

    def test_invalid_last_chunk_is_rejected(self):
        for body in (b"+0\r\n\r\n", b"0x0\r\n\r\n", b"0_0\r\n\r\n", b"0 \r\n\r\n", b"0\n\r\n"):
            with self.subTest(body=body), self.assertRaises(http.client.IncompleteRead):
                self.read_response(body, 1)

    def test_invalid_data_chunk_delimiter_is_rejected(self):
        with self.assertRaises(http.client.IncompleteRead):
            self.read_response(b"3\r\nabcXX0\r\n\r\n", 64)

    def test_valid_chunked_responses_are_preserved(self):
        for body, expected in (
            (b"0\r\n\r\n", b""),
            (b"00 \t;foo=bar\r\nX-Test: ok\r\n\r\n", b""),
            (b"1\r\na\r\n2;foo=bar\r\nbc\r\n0\r\n\r\n", b"abc"),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.read_response(body, 64), expected)


@unittest.skipUnless(shutil.which("openssl"), "local TLS fixture requires openssl")
class TestLampTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cert, key = Path(folder.name) / "cert.pem", Path(folder.name) / "key.pem"
        subprocess.run(
            ["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
             "-subj", "/CN=fritz.fixture", "-addext", "subjectAltName=DNS:fritz.fixture",
             "-keyout", os.fspath(key), "-out", os.fspath(cert)],
            check=True, capture_output=True,
        )
        cls.cert = cert.read_text()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.requests.append(("GET", self.path, None))
                if self.path == LOGIN:
                    self.reply(200, self.server.challenge_reply)
                else:
                    self.server.auth.append(self.headers.get("Authorization"))
                    self.reply(*self.server.get_reply)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                self.server.requests.append(("POST", self.path, parse_qs(body.decode("ascii"))))
                self.reply(200, self.server.session_reply)

            def do_PUT(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                self.server.requests.append(("PUT", self.path, json.loads(body)))
                self.server.auth.append(self.headers.get("Authorization"))
                self.reply(200, self.server.write_reply)

            def reply(self, status, body):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                headers = self.server.framing_headers.get(self.command)
                if headers is None:
                    headers = [("Content-Length", str(len(body) + self.server.length_extra.get(self.command, 0)))]
                for name, value in headers:
                    self.send_header(name, value)
                if status == 302:
                    self.send_header("Location", "/login")
                self.end_headers()
                if self.server.slow_body:
                    for octet in body:
                        self.wfile.write(bytes([octet]))
                        time.sleep(0.025)
                else:
                    self.wfile.write(body)

            def log_message(self, *_args):
                pass

        class FixtureServer(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                # Cancelling just after TLS can reset the server-side socket.
                import sys
                if isinstance(sys.exception(), (BrokenPipeError, ConnectionResetError)):
                    return
                super().handle_error(request, client_address)

        cls.server = FixtureServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        cls.server.socket = ctx.wrap_socket(cls.server.socket, server_side=True)
        thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.server.requests = []
        self.server.auth = []
        self.server.challenge_reply = (
            f"<SessionInfo><Challenge>{CHALLENGE}</Challenge><BlockTime>0</BlockTime></SessionInfo>".encode()
        )
        self.server.session_reply = (
            f"<SessionInfo><SID>{SID}</SID><Rights><Name>HomeAuto</Name><Access>2</Access></Rights></SessionInfo>".encode()
        )
        self.server.write_reply = b""
        self.server.slow_body = False
        self.server.length_extra = {}
        self.server.framing_headers = {}
        self.server.get_reply = (200, json.dumps(BULB).encode())
        original = socket.create_connection

        def only_test_server(address, timeout):
            self.assertEqual(address, ("192.168.13.5", 443))
            return original(self.server.server_address, timeout)

        socket_patch = patch("app.fritz_lamp_tls.socket.create_connection", side_effect=only_test_server)
        self.dial = socket_patch.start()
        self.addCleanup(socket_patch.stop)

    def client(self, name="fritz.fixture"):
        return LampGateway(name, "192.168.13.5", trust_pem=self.cert)

    def test_only_known_host_and_exact_payload_over_real_tls(self):
        client = self.client()
        gate = lambda: True
        sid = client.open_session("tester", "1example!", may_dispatch=gate)
        self.assertEqual(sid, SID)
        result = switch_actuator(
            UID, True, may_dispatch=gate,
            read=lambda path: client.read_unit(path, session=sid, may_dispatch=gate),
            write=lambda path, cmd: client.write_state(
                path, cmd["interfaces"]["onOffInterface"]["active"], session=sid, may_dispatch=gate
            ),
        )
        self.assertEqual(result, "accepted")
        self.assertEqual(self.server.requests,
                         [("GET", LOGIN, None), ("POST", LOGIN, {"username": ["tester"], "response": [RESPONSE]}),
                          ("GET", PATH, None), ("PUT", PATH, {"interfaces": {"onOffInterface": {"active": True}}})])
        self.assertEqual(self.server.auth, [f"AVM-SID {SID}", f"AVM-SID {SID}"])
        self.assertNotIn("1example!", str(self.server.requests))

    def test_timed_condition_reads_gateway_configuration_without_writing_it(self):
        from app.fritz_lamp_attempts import LampAttempts, dispatch_lamp

        unit = {**BULB, "timer": {"timerMode": "countdown", "countdown": {"mode": "turnOff", "time": 10}}}
        self.server.get_reply = (200, json.dumps(unit).encode())
        gateway = self.client()
        with tempfile.TemporaryDirectory() as root:
            kwargs = {"gateway": gateway, "session": SID, "may_dispatch": lambda: True}
            attempts = LampAttempts(Path(root) / "attempts.db")
            self.assertEqual("countdown_unverified", dispatch_lamp(attempts, 1, "wrong",
                             UID, True, required_off_countdown=12, **kwargs))
            self.assertEqual("accepted", dispatch_lamp(attempts, 1, "match",
                             UID, True, required_off_countdown=10, **kwargs))
            self.assertEqual("accepted", dispatch_lamp(attempts, 1, "match",
                             UID, True, required_off_countdown=10, **kwargs))
        config = PATH.replace("/overview/", "/configuration/")
        self.assertEqual([("GET", config, None), ("GET", config, None), ("GET", PATH, None),
                          ("PUT", PATH, {"interfaces": {"onOffInterface": {"active": True}}})],
                         self.server.requests)

    def test_queued_copy_switches_only_the_selected_zigbee_actuator_over_tls(self):
        from datetime import datetime, timedelta, timezone

        from app import workflow_local_lamp as lamp
        from app.fritz_lamp_config import LampProfile
        from app.v3_activity import ActivityStore
        from app.v3_jobs import JobStore, JobWorker

        uid = "Z0017880108AFB58C0B"
        target = f"/api/v0/smarthome/overview/units/{uid}"
        configuration = target.replace("/overview/", "/configuration/")
        self.server.get_reply = (200, json.dumps({
            **BULB, "UID": uid, "unitType": "avmPlugSocket",
            "timer": {"timerMode": "countdown", "countdown": {"mode": "turnOff", "time": 10}},
        }).encode())
        now = datetime.now(timezone.utc)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            event = ActivityStore(root).record(
                "document.copy_completed", "alice", event_id="copy_zigbee_tls", source="browser.document_copy"
            )
            profile = LampProfile(True, 12, "fritz.fixture", "192.168.13.5", uid, "tester", self.cert,
                                  event.event_type, True, 120, "Europe/Berlin", "1example!",
                                  "a" * 32, (now - timedelta(minutes=1)).isoformat(), required_off_countdown=10)
            source = Mock()
            source.load.return_value = profile
            jobs = JobStore(root)
            worker = JobWorker(jobs, {lamp.KIND: lambda job: lamp.deliver(root, job)}, "zigbee-tls-test")
            with (patch.object(lamp, "available", return_value=True),
                  patch.object(lamp, "_account", return_value=(12, 1)),
                  patch.object(lamp, "_clock", return_value=now + timedelta(seconds=5)),
                  patch.object(lamp, "settings", return_value=source),
                  patch.object(lamp, "_SESSION", ("", "", 0.0))):
                lamp.dispatch(root, event, "alice")
                lamp.dispatch(root, event, "alice")
                self.assertEqual(self.server.requests, [])
                result = worker.run_once()
                self.assertEqual(result.state, "succeeded", result.last_error)
                self.assertIsNone(worker.run_once())
                lamp.deliver(root, result)
                receipt, = lamp.management_view(root, "alice", 12)["receipts"]
                self.assertEqual(receipt["state"], "accepted")
        self.assertIn(("GET", configuration, None), self.server.requests)
        self.assertEqual(
            [request for request in self.server.requests if request[0] == "PUT"],
            [("PUT", target, {"interfaces": {"onOffInterface": {"active": True}}})],
        )

    def test_discovery_reads_fixed_list_and_never_switches(self):
        raw = [
            {**BULB, "UID": "lamp-2", "deviceUid": "parent", "name": "Same"},
            {**BULB, "UID": "lamp-1", "deviceUid": "parent", "name": "Same"},
            {**BULB, "UID": "grp-1", "name": "Group", "isGroupUnit": True},
            {**BULB, "UID": "Z0017880108AFB58C0B", "name": "Zigbee socket", "unitType": "avmPlugSocket"},
            {**BULB, "UID": "offline-1", "isConnected": False},
            {**BULB, "UID": "duplicate-1"}, {**BULB, "UID": "duplicate-1", "isGroupUnit": True},
        ]
        self.server.get_reply = (200, json.dumps(raw).encode())
        client = self.client()
        self.assertEqual(list_actuators(client.read_units(session=SID, may_dispatch=lambda: True)),
                         [("lamp-1", "Same"), ("lamp-2", "Same"), ("Z0017880108AFB58C0B", "Zigbee socket")])
        self.assertEqual(self.server.requests, [("GET", "/api/v0/smarthome/overview/units", None)])
        self.assertEqual(self.server.auth, [f"AVM-SID {SID}"])

    def test_login_block_unsupported_challenge_and_excessive_rounds_are_not_retried(self):
        for delay, challenge in (("60", CHALLENGE), ("0", "legacy"), ("0", "2$1000001$AB$1000$AB")):
            with self.subTest(delay=delay, challenge=challenge):
                self.server.requests = []
                self.server.challenge_reply = (
                    f"<SessionInfo><Challenge>{challenge}</Challenge><BlockTime>{delay}</BlockTime></SessionInfo>".encode()
                )
                with self.assertRaises(GatewayError):
                    self.client().open_session("tester", "1example!", may_dispatch=lambda: True)
                self.assertEqual(self.server.requests, [("GET", LOGIN, None)])
                self.assertEqual(self.server.auth, [])

    def test_read_only_session_or_zero_sid_are_rejected(self):
        baseline = self.server.session_reply
        for response in (baseline.replace(b"<Access>2", b"<Access>1"), baseline.replace(SID.encode(), b"0" * 16)):
            self.server.requests = []
            self.server.session_reply = response
            with self.assertRaises(GatewayError):
                self.client().open_session("tester", "1example!", may_dispatch=lambda: True)
            self.assertEqual([r[0] for r in self.server.requests], ["GET", "POST"])
            self.assertEqual(self.server.auth, [])

    def test_nonempty_write_reply_is_unconfirmed_and_is_not_retried(self):
        self.server.write_reply = b'{"errors":[]}'
        with self.assertRaises(GatewayError):
            self.client().write_state(PATH, False, session=SID, may_dispatch=lambda: True)
        self.assertEqual([r[0] for r in self.server.requests], ["PUT"])
        self.dial.assert_called_once()

    def test_truncated_json_reply_is_rejected(self):
        self.server.length_extra["GET"] = 1
        with self.assertRaises(GatewayError):
            self.client().read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertEqual(self.server.requests, [("GET", PATH, None)])
        self.dial.assert_called_once()

    def test_truncated_empty_write_reply_stays_unconfirmed_without_retry(self):
        from app.fritz_lamp_attempts import LampAttempts, dispatch_lamp

        self.server.length_extra["PUT"] = 1
        gateway = self.client()
        with tempfile.TemporaryDirectory() as root:
            attempts = LampAttempts(Path(root) / "attempts.db")
            kwargs = {"gateway": gateway, "session": SID, "may_dispatch": lambda: True}
            self.assertEqual("unconfirmed", dispatch_lamp(attempts, 1, "truncated", UID, True, **kwargs))
            self.assertEqual("unconfirmed", attempts.status(1, "truncated"))
            self.assertEqual("unconfirmed", dispatch_lamp(attempts, 1, "truncated", UID, True, **kwargs))
        self.assertEqual([("GET", PATH, None), ("PUT", PATH, {"interfaces": {"onOffInterface": {"active": True}}})],
                         self.server.requests)

    def test_ambiguous_write_framing_is_never_confirmed_or_retried(self):
        from app.fritz_lamp_attempts import LampAttempts, dispatch_lamp

        cases = (
            ([("Content-Length", "-1")], b""),
            ([("Content-Length", "+0")], b""),
            ([("Content-Length", "0"), ("Content-Length", "1")], b""),
            ([("Content-Length", "0, 1")], b""),
            ([("Content-Length", "0"), ("Content-Length", "0")], b""),
            ([("Content-Length", "invalid")], b""),
            ([("Transfer-Encoding", "gzip")], b""),
            ([("Transfer-Encoding", "chunked"), ("Content-Length", "0")], b"0\r\n\r\n"),
            ([("Transfer-Encoding", "chunked"), ("Transfer-Encoding", "gzip")], b"0\r\n\r\n"),
        )
        with tempfile.TemporaryDirectory() as root:
            attempts = LampAttempts(Path(root) / "attempts.db")
            gateway = self.client()
            kwargs = {"gateway": gateway, "session": SID, "may_dispatch": lambda: True}
            for index, (headers, body) in enumerate(cases):
                with self.subTest(headers=headers):
                    self.server.requests = []
                    self.server.framing_headers["PUT"] = headers
                    self.server.write_reply = body
                    event = f"ambiguous-{index}"
                    self.assertEqual("unconfirmed", dispatch_lamp(attempts, 1, event, UID, True, **kwargs))
                    self.assertEqual("unconfirmed", attempts.status(1, event))
                    self.assertEqual("unconfirmed", dispatch_lamp(attempts, 1, event, UID, True, **kwargs))
                    self.assertEqual(["GET", "PUT"], [row[0] for row in self.server.requests])

    def test_ambiguous_gateway_json_never_dispatches_a_write(self):
        from app.fritz_lamp_attempts import LampAttempts, dispatch_lamp

        valid = json.dumps(BULB).encode()
        cases = (
            b'{"isConnected":false,' + valid[1:],
            valid.replace(b'"isLockedDeviceApi": false',
                          b'"isLockedDeviceApi": true, "isLockedDeviceApi": false'),
            b'{"extra":NaN,' + valid[1:],
            b'{"extra":Infinity,' + valid[1:],
            b'{"extra":-Infinity,' + valid[1:],
        )
        with tempfile.TemporaryDirectory() as root:
            attempts = LampAttempts(Path(root) / "attempts.db")
            gateway = self.client()
            kwargs = {"gateway": gateway, "session": SID, "may_dispatch": lambda: True}
            for index, raw in enumerate(cases):
                with self.subTest(index=index):
                    self.assertNotEqual(valid, raw)
                    self.server.requests = []
                    self.server.get_reply = (200, raw)
                    event = f"ambiguous-json-{index}"
                    self.assertEqual("lamp_unavailable", dispatch_lamp(attempts, 1, event, UID, True, **kwargs))
                    self.assertIsNone(attempts.status(1, event))
                    self.assertEqual([("GET", PATH, None)], self.server.requests)

    def test_ambiguous_discovery_and_countdown_json_are_rejected(self):
        valid = json.dumps(BULB).encode()
        gateway = self.client()
        kwargs = {"session": SID, "may_dispatch": lambda: True}
        self.server.get_reply = (200, b'[{"UID":"other",' + valid[1:] + b']')
        with self.assertRaises(GatewayError):
            gateway.read_units(**kwargs)
        unit = {**BULB, "timer": {"timerMode": "countdown", "countdown": {"mode": "turnOff", "time": 10}}}
        raw = json.dumps(unit).encode().replace(b'"time": 10', b'"time": 2, "time": 10')
        self.server.get_reply = (200, raw)
        with self.assertRaises(GatewayError):
            gateway.read_unit_configuration(UID, **kwargs)
        self.assertEqual(["GET", "GET"], [row[0] for row in self.server.requests])

    def test_ambiguous_read_framing_is_rejected(self):
        self.server.framing_headers["GET"] = [("Content-Length", str(len(self.server.get_reply[1]))),
                                              ("Content-Length", "0")]
        with self.assertRaises(GatewayError):
            self.client().read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertEqual([("GET", PATH, None)], self.server.requests)

    def test_incomplete_chunked_write_reply_stays_unconfirmed_without_retry(self):
        from app.fritz_lamp_attempts import LampAttempts, dispatch_lamp

        self.server.framing_headers["PUT"] = [("Transfer-Encoding", "chunked")]
        cases = (
            b"0\r\n", b"0\r\n\n", b"0\r\nX-Test: ok\r\n",
            b"+0\r\n\r\n", b"0x0\r\n\r\n", b"0_0\r\n\r\n", b"0 \r\n\r\n", b"0\n\r\n",
            b"0\r\nX-Test: ok", b"0\r\n" + b"X-Test: a\r\n" * 6000 + b"\r\n",
        )
        with tempfile.TemporaryDirectory() as root:
            attempts = LampAttempts(Path(root) / "attempts.db")
            gateway = self.client()
            kwargs = {"gateway": gateway, "session": SID, "may_dispatch": lambda: True}
            for index, raw in enumerate(cases):
                with self.subTest(index=index):
                    self.server.requests = []
                    self.server.write_reply = raw
                    event = f"incomplete-chunk-{index}"
                    self.assertEqual("unconfirmed", dispatch_lamp(attempts, 1, event, UID, True, **kwargs))
                    self.assertEqual("unconfirmed", attempts.status(1, event))
                    self.assertEqual("unconfirmed", dispatch_lamp(attempts, 1, event, UID, True, **kwargs))
                    self.assertEqual(["GET", "PUT"], [row[0] for row in self.server.requests])

    def test_incomplete_chunked_read_reply_is_rejected(self):
        payload = json.dumps(BULB).encode()
        self.server.framing_headers["GET"] = [("Transfer-Encoding", "chunked")]
        chunk = f"{len(payload):x}\r\n".encode() + payload + b"\r\n0\r\n"
        self.server.get_reply = (200, chunk)
        with self.assertRaises(GatewayError):
            self.client().read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertEqual([("GET", PATH, None)], self.server.requests)
        self.server.get_reply = (200, chunk + b"\r\n")
        self.assertEqual(BULB, self.client().read_unit(PATH, session=SID, may_dispatch=lambda: True))

    def test_valid_close_delimited_and_chunked_empty_replies(self):
        for headers, body in (
            ([], b""),
            ([("Transfer-Encoding", "chunked")], b"0\r\n\r\n"),
            ([("Transfer-Encoding", "chunked")], b"0\r\nX-Test: ok\r\n\r\n"),
        ):
            with self.subTest(headers=headers):
                self.server.requests = []
                self.server.framing_headers["PUT"] = headers
                self.server.write_reply = body
                self.client().write_state(PATH, False, session=SID, may_dispatch=lambda: True)
                self.assertEqual(["PUT"], [row[0] for row in self.server.requests])

    def test_countdown_reads_only_selected_configuration_over_tls(self):
        unit = {**BULB, "timer": {"timerMode": "countdown", "countdown": {"mode": "turnOff", "time": 10}}}
        self.server.get_reply = (200, json.dumps(unit).encode())
        gateway = self.client()
        with self.assertRaises(ValueError):
            gateway.read_unit_configuration("other/../lamp", session=SID, may_dispatch=lambda: True)
        result = gateway.read_unit_configuration(UID, session=SID, may_dispatch=lambda: True)
        self.assertEqual(10, reported_off_countdown(result, UID))
        self.assertEqual(self.server.requests, [("GET", PATH.replace("/overview/", "/configuration/"), None)])
        self.assertEqual(self.server.auth, [f"AVM-SID {SID}"])
        self.dial.assert_called_once()

    def test_wrong_hostname_never_reaches_http(self):
        with self.assertRaises(GatewayCertificateError):
            self.client("other.fixture").read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertEqual(self.server.requests, [])

    def test_untrusted_certificate_never_reaches_http(self):
        with self.assertRaises(GatewayCertificateError):
            LampGateway("fritz.fixture", "192.168.13.5").read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertEqual(self.server.requests, [])

    def test_redirect_is_not_followed(self):
        self.server.get_reply = (302, b"")
        with self.assertRaises(GatewayError):
            self.client().read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertEqual(self.server.requests, [("GET", PATH, None)])
        self.dial.assert_called_once()

    def test_cancel_after_the_tls_handshake_sends_no_http(self):
        with self.assertRaises(DispatchCancelled):
            self.client().write_state(PATH, True, session=SID, may_dispatch=Mock(side_effect=[True, False]))
        self.assertEqual(self.server.requests, [])
        self.dial.assert_called_once()

    def test_unconfigured_target_never_dials(self):
        for address in ("127.0.0.1", "203.0.113.10", "::1", "fritz.box"):
            with self.assertRaises(ValueError):
                LampGateway("fritz.fixture", address)
        with self.assertRaises(ValueError):
            self.client().read_unit("/api/v0/smarthome/overview/templates/other", session=SID, may_dispatch=lambda: True)
        self.dial.assert_not_called()


    def test_response_deadline_caps_a_slow_stream_even_without_idle_timeout(self):
        self.server.slow_body = True
        start = time.monotonic()
        with patch("app.fritz_lamp_tls._WIRE_BUDGET", 0.18), self.assertRaises(GatewayError):
            self.client().read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertLess(time.monotonic() - start, 2.0)
        self.assertEqual(self.server.requests, [("GET", PATH, None)])

    def test_rejected_sid_distinguished_without_repeating_request(self):
        self.server.get_reply = (403, b"")
        with self.assertRaises(GatewaySessionRejected):
            self.client().read_unit(PATH, session=SID, may_dispatch=lambda: True)
        self.assertEqual(self.server.requests, [("GET", PATH, None)])

    def test_login_without_smart_home_write_is_rejected(self):
        self.server.session_reply = self.server.session_reply.replace(b"<Access>2", b"<Access>1")
        with self.assertRaises(GatewayLoginDenied):
            self.client().open_session("tester", "1example!", may_dispatch=lambda: True)
        self.assertEqual(["GET", "POST"], [row[0] for row in self.server.requests])
        self.assertEqual(self.server.auth, [])

    def test_unexpected_login_document_stops_without_posting_credentials(self):
        self.server.challenge_reply = b"<OtherResponse/>"
        with self.assertRaises(GatewayError):
            self.client().open_session("tester", "1example!", may_dispatch=lambda: True)
        self.assertEqual(self.server.requests, [("GET", LOGIN, None)])
        self.assertEqual(self.server.auth, [])

    def test_ambiguous_challenge_stops_before_post(self):
        baseline = self.server.challenge_reply
        for extra in (b"<BlockTime>60</BlockTime>", b"<Challenge>legacy</Challenge>"):
            with self.subTest(extra=extra):
                self.server.requests = []
                self.server.challenge_reply = baseline.replace(b"</SessionInfo>", extra + b"</SessionInfo>")
                with self.assertRaises(GatewayError):
                    self.client().open_session("tester", "1example!", may_dispatch=lambda: True)
                self.assertEqual(self.server.requests, [("GET", LOGIN, None)])
                self.assertEqual(self.server.auth, [])

    def test_ambiguous_session_never_grants_write_access(self):
        baseline = self.server.session_reply
        pair = b"<Name>HomeAuto</Name><Access>2</Access>"
        cases = (
            baseline.replace(b"</SID>", b"</SID><SID>0000000000000000</SID>"),
            baseline.replace(pair, pair + b"<Name>HomeAuto</Name><Access>1</Access>"),
            baseline.replace(pair, pair + pair),
            baseline.replace(b"</Rights>", b"</Rights><Rights><Name>HomeAuto</Name><Access>1</Access></Rights>"),
            baseline.replace(pair, pair + b"<Name>Other</Name>"),
            baseline.replace(b"<Access>2</Access>", b"<Access>2<Extra/></Access>"),
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertNotEqual(raw, baseline)
                self.server.requests = []
                self.server.session_reply = raw
                with self.assertRaises(GatewayError):
                    self.client().open_session("tester", "1example!", may_dispatch=lambda: True)
                self.assertEqual([row[0] for row in self.server.requests], ["GET", "POST"])
                self.assertEqual(self.server.auth, [])

    def test_distinct_additional_rights_are_accepted(self):
        self.server.session_reply = self.server.session_reply.replace(
            b"<Rights>", b"<Rights><Name>Dial</Name><Access>0</Access>"
        )
        self.assertEqual(self.client().open_session("tester", "1example!", may_dispatch=lambda: True), SID)
        self.assertEqual([row[0] for row in self.server.requests], ["GET", "POST"])
        self.assertEqual(self.server.auth, [])

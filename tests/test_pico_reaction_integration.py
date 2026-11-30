"""Verify locally timed firmware frames with production room state over loopback TLS.

GPIO is synthetic. The small test server intentionally replaces Flask login
with two fixture identities; it does not test application ingress or auth.
"""
import importlib.util
import json
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_MODEL = importlib.util.spec_from_file_location("pico_reaction_room_fixture_model", _ROOT / "app/kids_reaction_room.py")
_room = importlib.util.module_from_spec(_MODEL)
sys.modules[_MODEL.name] = _room
_MODEL.loader.exec_module(_room)

sys.path.insert(0, str(_ROOT / "hardware/kids-reaction-pico"))
try:
    from reaction_serial import ReactionSerial
    from reaction_station import ReactionStation
finally:
    sys.path.pop(0)


def locally_measured_frame(ticket):
    """Drive real firmware code with a synthetic switch and local monotonic clock."""
    now = 0
    frames = []
    levels = []

    def clock():
        return now

    def diff(a, b):
        return a - b

    firmware = ReactionSerial(ReactionStation(1, levels.append, clock, diff), clock, diff, frames.append)
    epoch = "0123456789abcdef"
    firmware.pump(False, f"HELLO {epoch}\nARM {epoch} {ticket} 1 0\n".encode())
    assert frames[-1] == f"TARGET {epoch} {ticket} 1 0\n".encode()
    now = 148
    firmware.pump(True)
    now = 173
    firmware.pump(True)
    assert frames[-1] == f"HIT {epoch} {ticket} 1 173 1\n".encode()
    assert levels[-1] is False
    return frames[-1]


@unittest.skipUnless(shutil.which("openssl"), "OpenSSL is needed for this loopback TLS test")
class PicoReactionIntegrationTests(unittest.TestCase):
    def test_local_pico_time_is_visible_to_two_clients_and_replay_does_not_score(self):
        game = _room.ReactionRooms()
        actors = {"host-fixture": (1, "browser-a"), "station-fixture": (2, "browser-b")}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                actor, browser = actors[self.headers["X-Fixture"]]
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                action = data.pop("action")
                token = data.pop("token", "")
                try:
                    if action in {"host", "join"}:
                        payload = game.enter(actor, browser, data.get("code"))
                        status = 201
                    else:
                        payload = game.act(actor, browser, token, action, data)
                        status = 200
                except _room.RoomError as err:
                    status, payload = err.status, {"error": err.code}
                encoded = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        with tempfile.TemporaryDirectory() as directory:
            cert = str(Path(directory) / "cert.pem")
            key = str(Path(directory) / "key.pem")
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                 "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                 "-keyout", key, "-out", cert],
                check=True, capture_output=True, timeout=15,
            )
            listener = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            listener.minimum_version = ssl.TLSVersion.TLSv1_2
            listener.load_cert_chain(cert, key)
            trusted = ssl.create_default_context(cafile=cert)
            trusted.minimum_version = ssl.TLSVersion.TLSv1_2
            self.assertGreaterEqual(listener.minimum_version, ssl.TLSVersion.TLSv1_2)
            with HTTPServer(("127.0.0.1", 0), Handler) as server:
                server.socket = listener.wrap_socket(server.socket, server_side=True)
                worker = threading.Thread(target=server.serve_forever, daemon=True)
                worker.start()
                self.addCleanup(worker.join, 5)
                try:
                    self.exercise(server.server_port, trusted)
                finally:
                    server.shutdown()

    def exercise(self, port, trusted):
        hosts = ["host-fixture", "station-fixture"]
        connections = [HTTPSConnection("127.0.0.1", port, context=trusted, timeout=5) for _ in hosts]
        for client in connections:
            self.addCleanup(client.close)

        def post(index, action, *, token="", **fields):
            client = connections[index]
            client.request("POST", "/fixture/room", json.dumps({"action": action, "token": token, **fields}),
                           {"Content-Type": "application/json", "X-Fixture": hosts[index]})
            response = client.getresponse()
            return response.status, json.loads(response.read())

        status, host = post(0, "host")
        self.assertEqual(201, status)
        status, guest = post(1, "join", code=host["join_code"])
        self.assertEqual(201, status)
        a, b = host["token"], guest["token"]
        status, room = post(0, "start", token=a, mode="practice")
        self.assertEqual(200, status)
        first = room["target"]["ticket"]
        self.assertEqual(200, post(0, "ack", token=a, ticket=first)[0])
        status, room = post(0, "press", token=a, ticket=first, ms=0)
        self.assertEqual(200, status)
        self.assertEqual(2, room["target"]["station"])
        second = room["target"]["ticket"]
        self.assertEqual(410, post(0, "state", token=b)[0])
        self.assertEqual(409, post(0, "ack", token=a, ticket=second)[0])
        self.assertEqual(200, post(1, "ack", token=b, ticket=second)[0])

        sent = locally_measured_frame(second)
        delay = time.monotonic()
        time.sleep(0.26)  # intentionally longer than the reported device interval
        _, _, ticket, local_id, elapsed, _ = sent.decode().split()
        self.assertEqual((second, 1), (int(ticket), int(local_id)))
        status, guest_done = post(1, "press", token=b, ticket=int(ticket), ms=int(elapsed))
        self.assertEqual(200, status)
        self.assertGreater(time.monotonic() - delay, int(elapsed) / 1000)
        status, host_done = post(0, "state", token=a)
        self.assertEqual(200, status)
        self.assertEqual(host_done["scores"], guest_done["scores"])
        self.assertEqual([{"id": 1, "hit": True, "ms": 0}, {"id": 2, "hit": True, "ms": 173}],
                         host_done["scores"][0]["rows"])
        self.assertEqual(409, post(1, "press", token=b, ticket=second, ms=173)[0])
        self.assertEqual(200, post(0, "stop", token=a)[0])
        self.assertEqual(410, post(1, "state", token=b)[0])

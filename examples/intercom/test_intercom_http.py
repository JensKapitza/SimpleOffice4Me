"""Loopback HTTP fixture exercising real SQLite and authorization decisions.

Not a deployable service. Accounts, clocks and images are only test fixtures.
"""
from http.client import HTTPConnection
from http import HTTPStatus
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import make_server, WSGIRequestHandler
import json
import secrets
import unittest

from floor_access import ButtonBinding, Ring, Scope, Viewer, live_view
from ring_ledger import RingLedger


# A synthetic 1 × 1 binary PPM, never a camera or a person's image.
def fixture_image(number):
    return b"P6\n1 1\n255\n" + bytes([number, 0, 0])


NOT_FOUND = (HTTPStatus.NOT_FOUND, {"error": "not found"})


class LocalFixture:
    def __init__(self, ledger, subjects, bindings):
        self.ledger = ledger
        self.subjects = subjects
        self.bindings = bindings
        self.now = 100
        self.open_calls = {}

    def binding_for_input(self, device, local_input):
        return self.bindings.get(device) if local_input == "ring" else None

    def ring(self, env, device):
        try:
            if env.get("CONTENT_TYPE") != "application/json":
                return HTTPStatus.BAD_REQUEST, {"error": "form"}
            size = int(env["CONTENT_LENGTH"])
            if not 1 <= size <= 128:
                return HTTPStatus.BAD_REQUEST, {"error": "form"}
            data = json.loads(env["wsgi.input"].read(size))
            if not isinstance(data, dict) or set(data) != {"counter"}:
                return HTTPStatus.BAD_REQUEST, {"error": "form"}
        except (KeyError, ValueError):
            return HTTPStatus.BAD_REQUEST, {"error": "form"}
        binding = self.bindings.get(device)
        if binding is None:
            return NOT_FOUND
        receipt = self.ledger.accept(binding, device, data["counter"], self.now)
        if receipt is None:
            return HTTPStatus.CONFLICT, {"error": "not accepted"}
        if receipt.created:
            ring = Ring(receipt.event, binding, receipt.received)
            self.open_calls[receipt.event] = ring
        return (HTTPStatus.CREATED if receipt.created else HTTPStatus.OK), {"id": receipt.event}

    def reconcile(self, env, device):
        try:
            if env.get("CONTENT_TYPE") != "application/json":
                raise ValueError
            size = int(env["CONTENT_LENGTH"])
            if not 1 <= size <= 128:
                raise ValueError
            data = json.loads(env["wsgi.input"].read(size))
            if not isinstance(data, dict) or set(data) != {"counter"}:
                raise ValueError
        except (KeyError, ValueError):
            return HTTPStatus.BAD_REQUEST, {"error": "form"}
        binding = self.bindings.get(device)
        if binding is None:
            return NOT_FOUND
        result = self.ledger.reconcile_after_disconnect(binding, device, data["counter"])
        if result is None:
            return NOT_FOUND
        if result.receipt is None:
            return HTTPStatus.OK, {"state": "not_actionable"}
        return HTTPStatus.OK, {"state": "accepted", "id": result.receipt.event}

    def active(self, viewer, ring, camera=None):
        binding = self.bindings.get(ring.button.device)
        return live_view(viewer, ring, binding, self.now, camera) if binding else ()

    def read(self, path, viewer):
        if path == ["calls"]:
            return HTTPStatus.OK, {"calls": sorted(
                event for event, ring in self.open_calls.items() if self.active(viewer, ring)
            )}
        if len(path) not in (2, 4) or path[0] != "calls":
            return NOT_FOUND
        ring = self.open_calls.get(path[1])
        if ring is None:
            return NOT_FOUND
        if len(path) == 4:
            if path[2] != "image" or not self.active(viewer, ring, path[3]):
                return NOT_FOUND
            return HTTPStatus.OK, fixture_image({"entry": 4, "hall": 9, "rear": 13}[path[3]])
        cameras = self.active(viewer, ring)
        if not cameras:
            return NOT_FOUND
        return HTTPStatus.OK, {"deadline": ring.deadline, "cameras": cameras}

    def __call__(self, env, start_response):
        subject = self.subjects.get(env.get("HTTP_AUTHORIZATION"))
        method = env.get("REQUEST_METHOD")
        path = env["PATH_INFO"].strip("/").split("/")
        answer = NOT_FOUND
        if method == "POST" and path == ["ring"] and isinstance(subject, str):
            answer = self.ring(env, subject)
        elif method == "POST" and path == ["reconcile"] and isinstance(subject, str):
            answer = self.reconcile(env, subject)
        elif method == "GET" and isinstance(subject, Viewer):
            answer = self.read(path, subject)
        status, payload = answer
        kind = "application/json"
        if isinstance(payload, bytes):
            kind = "image/x-portable-pixmap"
        else:
            payload = json.dumps(payload).encode("utf-8")
        start_response(f"{status.value} {status.phrase}", [
            ("Content-Type", kind), ("Content-Length", str(len(payload))),
            ("Cache-Control", "private, no-store"), ("X-Content-Type-Options", "nosniff"),
        ])
        return [payload]


class QuietHandler(WSGIRequestHandler):
    def log_message(self, fmt, *args):
        return


class IntercomFixture(unittest.TestCase):
    fixture_class = LocalFixture

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tokens = {name: "Bearer " + secrets.token_urlsafe(24)
                       for name in ("ring1", "ring2", "floor1-up", "floor1-down", "floor2", "admin")}
        floor1, floor2 = Scope("test-site", "floor-1"), Scope("test-site", "floor-2")
        bindings = {"door1": ButtonBinding("door1", floor1, ("hall", "entry"), "entry", 1),
                    "door2": ButtonBinding("door2", floor2, ("entry", "rear"), "rear", 1)}
        identities = ("door1", "door2", Viewer(floor1, True), Viewer(floor1, True),
                      Viewer(floor2, True), Viewer(floor1, True, True, configuration_admin=True))
        self.app = self.fixture_class(RingLedger(Path(temporary.name) / "fixture.db"),
                                dict(zip(self.tokens.values(), identities, strict=True)), bindings)
        self.server = make_server("127.0.0.1", 0, self.app, handler_class=QuietHandler)
        worker = Thread(target=self.server.serve_forever)
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.server.shutdown)

    def request(self, who, path, data=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            headers = {"Content-Type": "application/json"}
            if who:
                headers["Authorization"] = self.tokens[who]
            connection.request("POST" if data is not None else "GET", path,
                               None if data is None else json.dumps(data), headers)
            result = connection.getresponse()
            self.assertEqual("private, no-store", result.getheader("Cache-Control"))
            body = result.read()
            if result.getheader("Content-Type") == "application/json":
                body = json.loads(body)
            return result.status, body
        finally:
            connection.close()


class IntercomHttpTest(IntercomFixture):
    def test_scoped_concurrent_camera_list_and_two_displays_get_same_entry_photo(self):
        status, result = self.request("ring1", "/ring", {"counter": 1})
        self.assertEqual(201, status)
        event = result["id"]
        self.assertEqual((200, {"calls": [event]}), self.request("floor1-up", "/calls"))
        private = f"/calls/{event}"
        self.assertEqual((200, {"cameras": ["entry", "hall"], "deadline": 400}),
                         self.request("floor1-up", private))
        for display in ("floor1-up", "floor1-down"):
            self.assertEqual((200, fixture_image(4)), self.request(display, private + "/image/entry"))
        for who in ("floor2", "admin"):
            self.assertEqual((200, {"calls": []}), self.request(who, "/calls"))
        for who in ("floor2", "admin", None, "ring2"):
            self.assertEqual((404, {"error": "not found"}), self.request(who, private + "/image/entry"))
        self.assertEqual((404, {"error": "not found"}), self.request("floor1-up", private + "/image/rear"))

    def test_clock_expiry_and_exact_replay_not_ringing_twice(self):
        _, result = self.request("ring1", "/ring", {"counter": 1})
        self.app.now = 399
        private = "/calls/" + result["id"]
        self.assertEqual(200, self.request("floor1-up", private + "/image/entry")[0])
        self.assertEqual((200, result), self.request("ring1", "/ring", {"counter": 1}))
        self.app.now = 400
        self.assertEqual((404, {"error": "not found"}), self.request("floor1-up", private + "/image/entry"))
        self.assertEqual((200, {"calls": []}), self.request("floor1-down", "/calls"))
        self.assertEqual((200, result), self.request("ring1", "/ring", {"counter": 1}))
        self.assertEqual((200, {"calls": []}), self.request("floor1-up", "/calls"))

    def test_device_cannot_choose_floor_or_read_another_device(self):
        self.assertEqual(400, self.request("ring1", "/ring", {"counter": 1, "floor": "floor-2"})[0])
        self.assertEqual(404, self.request("floor1-up", "/ring", {"counter": 1})[0])
        status, first = self.request("ring1", "/ring", {"counter": 1})
        self.assertEqual(201, status)
        status, second = self.request("ring2", "/ring", {"counter": 1})
        self.assertEqual(201, status)
        self.assertNotEqual(first, second)
        self.assertEqual((200, {"calls": [first["id"]]}), self.request("floor1-up", "/calls"))
        self.assertEqual((200, {"calls": [second["id"]]}), self.request("floor2", "/calls"))

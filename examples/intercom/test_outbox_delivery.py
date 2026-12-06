"""Integration probe only: synthetic event, local SQLite and HTTP loopback."""
from contextlib import closing, contextmanager
from http import HTTPStatus
from http.client import HTTPConnection
from pathlib import Path
import json
import sqlite3
import subprocess
from dataclasses import replace
import sys

from device_event_codec import MAX_FRAME, NEW_OUTBOX, DeviceOutbox, decode_press, encode_ack
from floor_access import Ring
from ring_lease import RingLeases
from test_intercom_http import IntercomFixture, NOT_FOUND


class FixtureDisk:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            db.execute("PRAGMA synchronous=FULL")
            with db:
                yield db

    def initialize(self):
        with self.connect() as db:
            db.execute("CREATE TABLE state (id INTEGER PRIMARY KEY, record BLOB NOT NULL)")
            db.execute("INSERT INTO state VALUES (1, ?)", (NEW_OUTBOX,))

    def load(self):
        with self.connect() as db:
            return db.execute("SELECT record FROM state WHERE id=1").fetchone()[0]

    def replace(self, record):
        with self.connect() as db:
            db.execute("UPDATE state SET record=? WHERE id=1", (record,))


def framed_ring(app, env, device, leases=None):
    if env.get("CONTENT_TYPE") != "application/octet-stream":
        return HTTPStatus.BAD_REQUEST, {"error": "form"}
    try:
        size = int(env["CONTENT_LENGTH"])
        if not 1 <= size <= MAX_FRAME:
            raise ValueError
        counter, input_name = decode_press(env["wsgi.input"].read(size))
    except (KeyError, ValueError):
        return HTTPStatus.BAD_REQUEST, {"error": "form"}
    binding = app.binding_for_input(device, input_name)
    if binding is None:
        return NOT_FOUND
    if leases is not None and not leases.allows(binding, device, env.get("HTTP_X_RING_GENERATION"), app.now):
        return HTTPStatus.CONFLICT, {"error": "session closed"}
    receipt = app.ledger.accept(binding, device, counter, app.now)
    if receipt is None:
        return HTTPStatus.CONFLICT, {"error": "not accepted"}
    if receipt.created:
        app.open_calls[receipt.event] = Ring(receipt.event, binding, receipt.received)
    return (HTTPStatus.CREATED if receipt.created else HTTPStatus.OK), {
        "receipt": encode_ack(counter, receipt.event).decode("ascii"),
    }


class FrameFixture(IntercomFixture):
    def send_frame(self, token, frame, generation=None):
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)) as conn:
            headers = {"Content-Type": "application/octet-stream", "Authorization": self.tokens[token]}
            if generation is not None:
                headers["X-Ring-Generation"] = generation
            conn.request("POST", "/ring", frame, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())


class OutboxDeliveryTest(FrameFixture):
    def test_device_restart_and_discarded_receipt_deliver_one_ring(self):
        self.app.ring = lambda env, device: framed_ring(self.app, env, device)
        target = Path(self.app.ledger.path).with_name("client.db")
        disk = FixtureDisk(target)
        disk.initialize()
        original = subprocess.check_output(
            [sys.executable, "-c",
             "import sys; from test_outbox_delivery import DeviceOutbox, FixtureDisk; "
             "d=FixtureDisk(sys.argv[1]); "
             "sys.stdout.buffer.write(DeviceOutbox(d.load, d.replace).queue('ring'))", str(target)],
            cwd=Path(__file__).parent, timeout=5,
        )
        self.assertEqual(b"SO1 1 ring\n", original)

        self.assertEqual(404, self.send_frame("floor1-up", original)[0])
        self.assertEqual(404, self.send_frame("ring1", b"SO1 1 unknown\n")[0])
        self.assertEqual(400, self.send_frame("ring1", b"SO1 1 ring floor-2\n")[0])
        self.assertEqual((200, {"calls": []}), self.request("floor1-up", "/calls"))
        self.assertEqual(201, self.send_frame("ring1", original)[0])  # Receipt discarded.
        calls = self.request("floor1-up", "/calls")[1]["calls"]
        self.assertEqual(1, len(calls))
        first = calls[0]

        del disk
        reopened = FixtureDisk(target)
        resumed = DeviceOutbox(reopened.load, reopened.replace)
        self.assertEqual(original, resumed.pending())
        self.app.now = 103
        self.assertEqual((200, {"state": "accepted", "id": first}),
                         self.request("ring1", "/reconcile", {"counter": 1}))
        status, body = self.send_frame("ring1", resumed.pending())
        self.assertEqual(200, status)
        self.assertEqual(first, resumed.acknowledge(body["receipt"].encode("ascii")))
        self.assertIsNone(resumed.pending())
        self.assertEqual((200, {"calls": [first]}), self.request("floor1-down", "/calls"))
        self.assertEqual((200, {"calls": []}), self.request("floor2", "/calls"))
        self.assertEqual((200, {"calls": []}), self.request("admin", "/calls"))
        self.assertEqual(400, self.request("floor1-up", "/calls/" + first)[1]["deadline"])
        self.assertEqual(b"SO1 2 ring\n", resumed.queue("ring"))

    def test_disconnect_reconciliation_cannot_create_or_resurrect_a_delayed_ring(self):
        self.app.ring = lambda env, device: framed_ring(self.app, env, device)
        self.app.now = 999
        payload = {"counter": 1}
        self.assertEqual(404, self.request("floor1-up", "/reconcile", payload)[0])
        self.assertEqual(404, self.request("admin", "/reconcile", payload)[0])
        self.assertEqual((200, {"state": "not_actionable"}),
                         self.request("ring1", "/reconcile", payload))
        self.app.ledger = type(self.app.ledger)(self.app.ledger.path)
        self.assertEqual(409, self.send_frame("ring1", b"SO1 1 ring\n")[0])
        self.assertEqual((200, {"calls": []}), self.request("floor1-up", "/calls"))
        self.assertEqual(201, self.send_frame("ring2", b"SO1 1 ring\n")[0])
        self.assertEqual(201, self.send_frame("ring1", b"SO1 2 ring\n")[0])
        self.assertEqual(1, len(self.request("floor1-up", "/calls")[1]["calls"]))

    def test_expired_generation_rejects_delayed_original_before_any_reconciliation(self):
        leases = RingLeases()
        self.app.ring = lambda env, device: framed_ring(self.app, env, device, leases)
        old = leases.open(self.app.bindings["door1"], "door1", self.app.now)
        missed = b"SO1 1 ring\n"
        self.app.now = 115
        self.assertEqual(409, self.send_frame("ring1", missed, old)[0])
        self.assertEqual((200, {"calls": []}), self.request("floor1-up", "/calls"))
        fresh = leases.open(self.app.bindings["door1"], "door1", self.app.now)
        self.assertNotEqual(old, fresh)
        self.assertEqual(409, self.send_frame("ring1", missed, old)[0])
        self.assertEqual(409, self.send_frame("ring2", missed, fresh)[0])
        self.assertEqual((200, {"state": "not_actionable"}),
                         self.request("ring1", "/reconcile", {"counter": 1}))
        self.assertEqual(409, self.send_frame("ring1", missed, fresh)[0])
        self.assertEqual(201, self.send_frame("ring1", b"SO1 2 ring\n", fresh)[0])
        self.assertEqual(1, len(self.request("floor1-up", "/calls")[1]["calls"]))

    def test_new_generation_invalidates_previous_one_even_before_its_timeout(self):
        leases = RingLeases()
        self.app.ring = lambda env, device: framed_ring(self.app, env, device, leases)
        binding = self.app.bindings["door1"]
        old = leases.open(binding, "door1", self.app.now)
        self.app.now = 102
        fresh = leases.open(binding, "door1", self.app.now)
        self.assertEqual(409, self.send_frame("ring1", b"SO1 1 ring\n", old)[0])
        self.assertEqual(409, self.send_frame("ring1", b"SO1 2 ring\n")[0])
        self.assertEqual(201, self.send_frame("ring1", b"SO1 2 ring\n", fresh)[0])

    def test_generation_is_invalid_after_binding_change_or_server_restart(self):
        leases = RingLeases()
        binding = self.app.bindings["door1"]
        generation = leases.open(binding, "door1", 10)
        self.assertTrue(leases.allows(binding, "door1", generation, 10))
        self.assertFalse(leases.allows(binding, "door1", generation, 9))
        self.assertFalse(RingLeases().allows(binding, "door1", generation, 10))
        self.assertFalse(leases.allows(replace(binding, revision=2), "door1", generation, 10))
        self.assertFalse(leases.allows(replace(binding, enabled=False), "door1", generation, 10))

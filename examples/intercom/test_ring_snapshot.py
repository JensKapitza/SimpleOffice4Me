from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
import socket
import ssl
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from PIL import Image

from device_event_codec import decode_ack, encode_press
from floor_access import ButtonBinding, Scope, Viewer
from loopback_test_credentials import EndpointFixtures
from ring_ledger import RingLedger
from ring_snapshot import _HEADER, _MARKER, RingSnapshotReceiver, send_snapshot
from run_station import optional_snapshot_receiver
from send_door_ring import DoorSnapshotWorker, fingerprint, operate
from standalone_chime import StandaloneChime
from station_receiver import StationReceiver


class SnapshotTLS(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.tls = EndpointFixtures(Path(temp.name))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.ledger = RingLedger(Path(temp.name) / "floor.sqlite")
        self.scope = Scope("home", "upstairs")
        self.binding = ButtonBinding("door", self.scope, (), "", 1)
        self.viewer = Viewer(self.scope, True, True)
        self.now = 100
        self.receiver = RingSnapshotReceiver(self.ledger, self.binding, self.pin("door"), clock=lambda: self.now)
        self.tones = []
        self.chime = StandaloneChime(self.ledger, lambda: self.tones.append("ring"))
        self.addCleanup(self.chime.close)

    def pin(self, label):
        return fingerprint(self.tls.pairs[label][0])

    def client(self, label="door"):
        context = self.tls.context(label, False)
        context.check_hostname = True
        return context

    @contextmanager
    def endpoint(self, handler):
        with socket.socket() as listener, ThreadPoolExecutor(1) as pool:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(4)
            server = self.tls.context("floor", True)

            def accept():
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(3)
                    with server.wrap_socket(conn, server_side=True) as channel:
                        return handler(channel)

            future = pool.submit(accept)
            yield listener.getsockname(), future
            future.result(timeout=5)

    def ring(self, counter):
        receiver = StationReceiver(self.scope, [(self.pin("door"), self.binding)], self.chime)
        with self.endpoint(lambda tls: receiver.exchange(tls, self.now)) as (address, receipt):
            with socket.create_connection(address, timeout=2) as raw:
                with self.client().wrap_socket(raw, server_hostname="floor") as channel:
                    channel.sendall(encode_press(counter, "ring"))
                    with channel.makefile("rb") as fp:
                        event = decode_ack(fp.readline(97), counter)
            result = receipt.result(timeout=2)
            if result.tone_job is not None:
                result.tone_job.result(timeout=2)
        return event

    def snapshot(self, event, jpeg, *, client="door", pin=None):
        with self.endpoint(self.receiver.exchange) as (address, received):
            try:
                sent = send_snapshot(address, self.client(client), "floor", pin or self.pin("floor"), event, jpeg)
            except OSError:
                sent = False
        return sent, received.result()

    @staticmethod
    def jpeg(size=(160, 120)):
        data = BytesIO()
        Image.new("RGB", size, (109, 52, 18)).save(data, format="JPEG", comment=b"camera-secret")
        return data.getvalue()

    def test_ring_then_decodable_image_only_for_called_floor(self):
        event = self.ring(1)
        self.assertEqual(["ring"], self.tones)
        self.assertEqual((True, True), self.snapshot(event, self.jpeg()))
        with Image.open(BytesIO(self.receiver.snapshot(self.viewer, event))) as frame:
            frame.load()
            self.assertEqual((160, 120), frame.size)
            self.assertNotIn("comment", frame.info)
            self.assertNotIn(b"camera-secret", self.receiver.snapshot(self.viewer, event))
        for viewer in (Viewer(Scope("home", "downstairs"), True, True),
                       Viewer(self.scope, True, True, True), Viewer(self.scope, True)):
            self.assertIsNone(self.receiver.snapshot(viewer, event))
        self.now += 300
        self.assertIsNone(self.receiver.snapshot(self.viewer, event))
        self.assertEqual(["ring"], self.tones)

    def test_refuses_unpaired_certificate_wrong_floor_pin_and_invented_event(self):
        event = self.ring(1)
        for wrong in [(event, "other", None), (event, "door", self.pin("other")), ("1" * 32, "door", None)]:
            with self.subTest(wrong=wrong):
                self.assertEqual((False, False), self.snapshot(wrong[0], self.jpeg(), client=wrong[1], pin=wrong[2]))
        self.assertIsNone(self.receiver.snapshot(self.viewer, event))

    def test_old_oversized_truncated_and_duplicate_cannot_replace_current(self):
        older = self.ring(1)
        event = self.ring(2)
        for key, image in [(older, self.jpeg()), (event, self.jpeg((641, 1))), (event, self.jpeg()[:-12])]:
            self.assertEqual((False, False), self.snapshot(key, image))
        self.assertEqual((True, True), self.snapshot(event, self.jpeg()))
        original = self.receiver.snapshot(self.viewer, event)
        self.assertEqual((False, False), self.snapshot(event, self.jpeg((32, 32))))
        self.assertEqual(original, self.receiver.snapshot(self.viewer, event))
        self.assertEqual(["ring", "ring"], self.tones)

    def test_late_upload_refused_even_while_an_earlier_image_could_be_visible(self):
        event = self.ring(1)
        self.now += 20
        self.assertEqual((False, False), self.snapshot(event, self.jpeg()))

    def test_stalled_picture_does_not_hold_ring_listener_or_effect(self):
        event = self.ring(1)
        ready = Event()

        def wait_then_receive(channel):
            ready.set()
            return self.receiver.exchange(channel)

        with patch("ring_snapshot._TIMEOUT", 0.4), self.endpoint(wait_then_receive) as (address, received):
            with socket.create_connection(address, timeout=2) as raw:
                with self.client().wrap_socket(raw, server_hostname="floor") as channel:
                    channel.sendall(_HEADER.pack(_MARKER, bytes.fromhex(event), 250))
                    self.assertTrue(ready.wait(1))
                    self.assertNotEqual(event, self.ring(2))
                    self.assertEqual(["ring", "ring"], self.tones)
                    self.assertFalse(received.result(timeout=2))

    def test_real_door_outbox_drives_optional_private_receiver_after_ack(self):
        self.now = int(time.time())
        door, door_key = self.tls.pairs["door"]
        db = self.ledger.path.with_name("door.sqlite")
        receiver = StationReceiver(self.scope, [(self.pin("door"), self.binding)], self.chime)
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            image_port = reserve.getsockname()[1]
        args = Namespace(command="init", ca=str(self.tls.ca), cert=str(door), key=str(door_key),
                         floor_fingerprint=self.pin("floor"), server_name="floor", input="ring",
                         host="127.0.0.1", snapshot_port=image_port,
                         camera_backend="debian-libcamera", camera_id="/base/imx708@1a")
        with optional_snapshot_receiver("127.0.0.1", image_port, self.tls.context("floor", True),
                                        self.ledger, self.binding, self.pin("door")) as images:
            self.assertIsNotNone(images)
            with self.endpoint(lambda tls: receiver.exchange(tls, self.now)) as (address, receipt):
                args.port = address[1]
                self.assertEqual(0, operate(args, db))
                args.command = "ring"
                worker = DoorSnapshotWorker(args)
                try:
                    with patch("csi_snapshot.capture_snapshot", return_value=self.jpeg()) as camera:
                        self.assertEqual(0, operate(args, db, physical=True, snapshot=worker.submit))
                        worker.close()
                        camera.assert_called_once_with("debian-libcamera", "/base/imx708@1a")
                finally:
                    worker.close()
                event = receipt.result(timeout=2).receipt.event
                self.assertIsNotNone(images.snapshot(self.viewer, event))
                self.assertIsNone(images.snapshot(Viewer(self.scope, True, True, True), event))
            args.command = "retry"
            self.assertEqual(0, operate(args, db, snapshot=lambda _: self.fail("retry invoked camera")))
        self.assertIsNone(images.snapshot(self.viewer, event))

    def test_occupied_image_port_leaves_ring_available(self):
        with socket.socket() as conflict:
            conflict.bind(("127.0.0.1", 0))
            conflict.listen(1)
            with optional_snapshot_receiver("127.0.0.1", conflict.getsockname()[1],
                                            self.tls.context("floor", True), self.ledger,
                                            self.binding, self.pin("door")) as images:
                self.assertIsNone(images)
                self.assertTrue(self.ring(1))
                self.assertEqual(["ring"], self.tones)

    def test_camera_failure_leaves_durable_ring_and_never_opens_image_socket(self):
        self.now = int(time.time())
        door, door_key = self.tls.pairs["door"]
        db = self.ledger.path.with_name("door.sqlite")
        receiver = StationReceiver(self.scope, [(self.pin("door"), self.binding)], self.chime)
        with self.endpoint(lambda tls: receiver.exchange(tls, self.now)) as (address, receipt):
            args = Namespace(command="init", ca=str(self.tls.ca), cert=str(door), key=str(door_key),
                             floor_fingerprint=self.pin("floor"), server_name="floor", input="ring",
                             host=address[0], port=address[1], snapshot_port=65535)
            self.assertEqual(0, operate(args, db))
            args.command = "ring"
            worker = DoorSnapshotWorker(args)
            with patch("csi_snapshot.capture_snapshot", side_effect=OSError("test camera unavailable")), \
                    patch("ring_snapshot.send_snapshot") as outbound:
                try:
                    self.assertEqual(0, operate(args, db, physical=True, snapshot=worker.submit))
                finally:
                    worker.close()
                outbound.assert_not_called()
            self.assertTrue(receipt.result(timeout=2).receipt.created)
            receipt.result().tone_job.result(timeout=2)
            self.assertEqual(["ring"], self.tones)

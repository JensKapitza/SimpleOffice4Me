"""Actual mutually authenticated socket exchange, on an isolated local pair."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import socket
import ssl
import tempfile
import unittest

from device_event_codec import decode_ack, encode_press
from floor_access import ButtonBinding, Scope
from ring_ledger import RingLedger
from standalone_chime import StandaloneChime
from station_receiver import StationReceiver
from test_peer_tls_delivery import EndpointFixtures


class ReceiverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.endpoints = EndpointFixtures(Path(temp.name))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tones = []
        self.chime = StandaloneChime(RingLedger(Path(temp.name) / "receiver.db"),
                                    lambda: self.tones.append("tone"))
        self.addCleanup(self.chime.close)
        self.scope = Scope("fixture", "floor")
        self.binding = ButtonBinding("door", self.scope, ("entry",), "entry", 1)
        self.receiver = StationReceiver(self.scope, [(self.pin("door"), self.binding)], self.chime)

    def pin(self, label):
        cert = self.endpoints.pairs[label][0].read_text()
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest()

    def attempt(self, frame, client="door", counter_time=100):
        def receive(connection):
            with self.endpoints.context("floor", True).wrap_socket(connection, server_side=True) as channel:
                return self.receiver.exchange(channel, counter_time)

        a, b = socket.socketpair()
        with a, b, ThreadPoolExecutor(max_workers=1) as pool:
            a.settimeout(4)
            b.settimeout(4)
            receive_job = pool.submit(receive, b)
            with self.endpoints.context(client, False).wrap_socket(a) as channel:
                self.assertTrue(self.endpoints.authenticates(channel, "floor"))
                try:
                    channel.sendall(frame)
                    with channel.makefile("rb") as stream:
                        reply = stream.readline(96)
                except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError):
                    reply = b""
            return reply, receive_job.result(timeout=4)

    def test_paired_door_gets_durable_receipt_and_tone_without_office(self):
        frame = encode_press(1, "ring")
        ack, first = self.attempt(frame)
        self.assertEqual(first.receipt.event, decode_ack(ack, 1))
        self.assertEqual("played-by-adapter", first.tone_job.result(timeout=1))
        replay, second = self.attempt(frame, counter_time=101)
        self.assertEqual(ack, replay)
        self.assertEqual("already-accepted", second.tone)
        self.assertEqual(["tone"], self.tones)

    def test_other_certificate_and_unassigned_input_never_ring(self):
        self.assertEqual((b"", None), self.attempt(encode_press(1, "ring"), client="other"))
        self.assertEqual((b"", None), self.attempt(encode_press(1, "unassigned")))
        self.assertEqual([], self.tones)
        ack, result = self.attempt(encode_press(1, "ring"))
        self.assertTrue(result.receipt.created)
        self.assertEqual(result.receipt.event, decode_ack(ack, 1))

    def test_rejects_foreign_floor_and_two_fingerprints_for_one_device(self):
        with self.assertRaises(ValueError):
            StationReceiver(Scope("fixture", "another"), [(self.pin("door"), self.binding)], self.chime)
        with self.assertRaises(ValueError):
            StationReceiver(self.scope, [(self.pin("door"), self.binding), (self.pin("other"), self.binding)], self.chime)

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Event
import unittest
import wave

from floor_access import ButtonBinding, Scope
from ring_ledger import RingLedger
from standalone_chime import StandaloneChime


class ChimeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ledger = RingLedger(root / "rings.db")
        self.binding = ButtonBinding("door", Scope("house", "floor"), ("front",), "front", 1)
        self.wav = root / "sound.wav"
        with wave.open(str(self.wav), "wb") as target:
            target.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            target.writeframes(b"\x00\x20\x00\xe0" * 800)
        self.tones = []

    def play_fixture(self):
        with wave.open(str(self.wav), "rb") as source:
            self.tones.append(source.readframes(source.getnframes()))

    def test_receipt_and_tone_work_with_no_camera_or_office(self):
        receiver = StandaloneChime(self.ledger, self.play_fixture)
        first = receiver.receive(self.binding, "door", 1, 1)
        self.assertEqual("played-by-adapter", first.tone)
        repeat = receiver.receive(self.binding, "door", 1, 2)
        self.assertEqual(first.receipt.event, repeat.receipt.event)
        self.assertEqual("already-accepted", repeat.tone)
        self.assertIsNone(receiver.receive(self.binding, "other-floor", 2, 2))
        self.assertEqual(1, len(self.tones))
        self.assertEqual(3200, len(self.tones[0]))

    def test_stalled_picture_does_not_block_another_ring(self):
        started, release = Event(), Event()
        calls = []

        def camera(event):
            calls.append(event)
            started.set()
            release.wait(5)
            raise TimeoutError("synthetic camera timeout")

        receiver = StandaloneChime(self.ledger, self.play_fixture, camera)
        self.addCleanup(receiver.close)
        workers = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(workers.shutdown)
        self.addCleanup(release.set)
        first = workers.submit(receiver.receive, self.binding, "door", 1, 10).result(timeout=1)
        self.assertTrue(started.wait(1))
        second = workers.submit(receiver.receive, self.binding, "door", 2, 11).result(timeout=1)
        self.assertEqual("played-by-adapter", second.tone)
        self.assertEqual([first.receipt.event], calls)
        self.assertEqual(2, len(self.tones))

    def test_tone_error_not_falsely_reported_as_playback(self):
        def disconnected():
            raise OSError("no output")
        receiver = StandaloneChime(self.ledger, disconnected)
        result = receiver.receive(self.binding, "door", 1, 1)
        self.assertTrue(result.receipt.created)
        self.assertEqual("unavailable", result.tone)

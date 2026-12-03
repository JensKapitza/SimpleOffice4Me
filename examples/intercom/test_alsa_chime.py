"""Execute a synthetic aplay process; never open a host audio device."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from alsa_chime import AlsaChime
from floor_access import ButtonBinding, Scope
from ring_ledger import RingLedger
from standalone_chime import StandaloneChime


@unittest.skipUnless(sys.platform.startswith("linux"), "Debian ALSA preview")
class AlsaChimeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.wav = self.root / "chime.wav"
        self.samples = bytes.fromhex("002000e0") * 160
        self.make_wav(self.samples)
        self.player = self.root / "fake-aplay"
        self.patch_player = patch("alsa_chime._APLAY", str(self.player))
        self.patch_player.start()
        self.addCleanup(self.patch_player.stop)

    def make_wav(self, samples):
        with wave.open(str(self.wav), "wb") as target:
            target.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            target.writeframes(samples)

    def executable(self, body):
        self.player.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
        self.player.chmod(0o700)

    def receiver(self):
        receiver = StandaloneChime(RingLedger(self.root / "rings.db"), self.adapter())
        self.addCleanup(receiver.close)
        return receiver

    def adapter(self):
        return AlsaChime("plughw:CARD=USB,DEV=0", self.wav)

    def test_receipt_delivers_the_preloaded_samples_to_exact_device_once(self):
        captured = self.root / "played"
        self.executable(
            "import sys\nfrom pathlib import Path\n"
            "assert sys.argv[1:] == ['--quiet', '--nonblock', '--device=plughw:CARD=USB,DEV=0', "
            "'--file-type=raw', '--channels=1', '--format=S16_LE', '--rate=8000']\n"
            f"with Path({str(captured)!r}).open('ab') as out:\n"
            "    out.write(sys.stdin.buffer.read())\n"
        )
        receiver = self.receiver()
        self.wav.unlink()
        binding = ButtonBinding("door", Scope("house", "floor"), ("front",), "front", 1)
        result = receiver.receive(binding, "door", 1, 1)
        self.assertTrue(result.receipt.created)
        self.assertEqual("played-by-adapter", result.tone_job.result(timeout=2))
        self.assertEqual("already-accepted", receiver.receive(binding, "door", 1, 2).tone)
        self.assertEqual(self.samples, captured.read_bytes())

    def test_missing_busy_and_hung_process_do_not_claim_playback(self):
        receiver = self.receiver()
        binding = ButtonBinding("door", Scope("house", "floor"), ("front",), "front", 1)
        for counter, script in enumerate((None, "raise SystemExit(1)", "import time; time.sleep(20)"), 1):
            with self.subTest(script=script), patch("alsa_chime._MAX_SECONDS", 0.1):
                if script is not None:
                    self.executable(script)
                result = receiver.receive(binding, "door", counter, counter)
                self.assertTrue(result.receipt.created)
                self.assertEqual("unavailable", result.tone_job.result(timeout=2))

    def test_audio_report_changes_state_without_affecting_receipts(self):
        reports = []
        adapter = AlsaChime("plughw:CARD=USB,DEV=0", self.wav, report=reports.append)
        receiver = StandaloneChime(RingLedger(self.root / "diagnostics.db"), adapter)
        self.addCleanup(receiver.close)
        binding = ButtonBinding("door", Scope("house", "floor"), ("front",), "front", 1)
        states = ("unavailable", "unavailable", "played-by-adapter", "played-by-adapter", "unavailable")
        for counter, state in enumerate(states, 1):
            if counter == 3:
                self.executable("import sys; sys.stdin.buffer.read()")
            if counter == 5:
                self.player.unlink()
            result = receiver.receive(binding, "door", counter, counter)
            self.assertTrue(result.receipt.created)
            self.assertEqual(state, result.tone_job.result(timeout=2))
            self.assertEqual("already-accepted", receiver.receive(binding, "door", counter, counter).tone)
        self.assertEqual([False, True, False], reports)

    def test_invalid_device_and_local_file_are_rejected(self):
        for pcm in ("default", "--help", "hw:USB,0 extra", "hw:2,0\n"):
            with self.subTest(pcm=pcm), self.assertRaises(ValueError):
                AlsaChime(pcm, self.wav)
        pipe = self.root / "pipe"
        os.mkfifo(pipe)
        link = self.root / "link"
        link.symlink_to(self.wav)
        with self.assertRaises(ValueError):
            AlsaChime("hw:0,0", pipe)
        with self.assertRaises(OSError):
            AlsaChime("hw:0,0", link)
        self.make_wav(self.samples * 76)
        with self.assertRaises(ValueError):
            self.adapter()
        self.make_wav(self.samples)
        self.wav.write_bytes(self.wav.read_bytes()[:-2])
        with self.assertRaises(ValueError):
            self.adapter()

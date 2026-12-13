"""Lossless archive tests for sample-wise WAV prediction."""
import random
import shutil
import struct
import subprocess
import tempfile
import tracemalloc
import unittest
import zlib
from pathlib import Path

from app.simpleoffice_file import _pack_with_profile
from app.simpleoffice_file_pcm import planes, variants
from app.simpleoffice_file_structures import _chunks


def chunk(tag, data):
    return struct.pack("<4sI", tag, len(data)) + data + (b"\x7f" if len(data) % 2 else b"")


def fixture(stereo=True, kind=1):
    channels = 2 if stereo else 1
    data = struct.pack("<HHIIHH", kind, channels, 48000, 96000 * channels, 2 * channels, 16)
    rng = random.Random(12)
    audio = bytearray()
    for i in range(32000):
        val = ((i * 919 + i * i) % 65536) - 32768
        audio.extend(struct.pack("<h", val))
        if stereo:
            audio.extend(struct.pack("<h", (val + rng.randint(-7, 7) + 32768) % 65536 - 32768))
    payload = b"WAVE" + chunk(b"fmt ", data) + chunk(b"JUNK", b"aaa") + chunk(b"data", audio) + chunk(b"LIST", b"tail")
    return b"RIFF" + struct.pack("<I", len(payload)) + payload + b"trailer"


class PCMPredictorTests(unittest.TestCase):
    def test_stereo_difference_keeps_compact_working_memory(self):
        frames = 65536
        raw = struct.pack("<hh", -32768, 12345) * frames
        tracemalloc.start()
        try:
            encoded = planes(raw, 2, 2, 1)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        zeros = bytes(frames - 1)
        self.assertEqual(encoded, b"\xff" + zeros + b"\xff" + zeros + b"\x8d" + zeros + b"\x9f" + zeros)
        self.assertLess(peak, 5 * len(raw))

    def test_declines_non_pcm(self):
        raw = fixture(kind=3)
        self.assertEqual(list(variants(raw, _chunks(raw, "little"))), [])

    @unittest.skipUnless(shutil.which("node"), "requires Node for real offline decoder")
    def test_pcm_candidates_preserve_stereo_mono_padding_and_trailing_bytes(self):
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = """const fs=require('node:fs'), assert=require('node:assert/strict'); require(process.argv[1]);
(async () => {
 const unpack = path => SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(path)));
 const {data} = await unpack(process.argv[2]);
 assert.deepEqual(Buffer.from(data),fs.readFileSync(process.argv[3]));
 for (const bad of process.argv.slice(4)) await assert.rejects(unpack(bad), /invalid archive/);
})().catch(e=>{console.error(e);process.exitCode=1})"""
        for stereo in (True, False):
            with self.subTest(stereo=stereo), tempfile.TemporaryDirectory() as name:
                path = Path(name)
                raw = fixture(stereo)
                archive, stats = _pack_with_profile(raw, "test.wav")
                self.assertIn("PCM-Vorhersage", stats["mode"])
                self.assertLess(len(archive), stats["sizes"]["WAV · Nachbar-Differenz + Deflate"])
                (path / "archive").write_bytes(archive)
                (path / "raw").write_bytes(raw)
                at = 16 + len("test.wav")
                body = zlib.decompress(archive[at:])
                self.assertEqual(body[:4], b"PCM1")
                for name, changes in (("bad-channels", {12: 255}), ("bad-predictor", {13: 0}), ("bad-offset", {7: 255})):
                    malformed = bytearray(body)
                    for index, value in changes.items():
                        malformed[index] = value
                    (path / name).write_bytes(archive[:at] + zlib.compress(malformed))
                subprocess.run(["node", "-e", js, str(decoder), str(path / "archive"), str(path / "raw"),
                                *[str(p) for p in sorted(path.glob("bad-*"))]], check=True)

if __name__ == "__main__":
    unittest.main()

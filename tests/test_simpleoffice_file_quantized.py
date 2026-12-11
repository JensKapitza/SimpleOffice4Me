"""Lossless reconstruction from a quantized model and its exact correction."""
import hashlib
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest
import zlib

from app.simpleoffice_file import HEADER, MAGIC, _pack_with_profile
from app.simpleoffice_file_quantized import layout


def fixture(size):
    rng = random.Random(44)
    return bytes((((i // 32 * 7) % 64) << 2) | rng.randrange(4) for i in range(size))


def archive_with_layout(raw, model):
    name = b"example.bin"
    return HEADER.pack(MAGIC, 10, 0, len(name), len(raw), zlib.crc32(raw)) + name + zlib.compress(model)


class QuantizedPhaseTests(unittest.TestCase):
    def test_exact_model_only_wins_by_full_size(self):
        raw = fixture(65536)
        baseline, _ = _pack_with_profile(raw, "example.bin", use_structure=False)
        archive, report = _pack_with_profile(raw, "example.bin")
        self.assertIn("Näherung", report["mode"])
        self.assertEqual(archive[4], 10)
        self.assertEqual(min(report["sizes"].values()), len(archive))
        self.assertLess(len(archive), len(baseline))

    def test_random_bytes_keep_existing_archive(self):
        raw = hashlib.shake_256(b"random").digest(65536)
        archive, report = _pack_with_profile(raw, "random.bin")
        self.assertFalse(any(x.startswith("Näherung") for x in report["sizes"]))
        self.assertEqual(_pack_with_profile(raw, "random.bin", use_structure=False)[0], archive)

    @unittest.skipUnless(shutil.which("node"), "requires Node for real decoder")
    def test_offline_decoder_restores_all_widths_and_rejects_bad_corrections(self):
        raw = fixture(13001)  # partial byte in all three repairs
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = """const fs=require('node:fs'),path=require('node:path'),a=require('node:assert/strict');
require(process.argv[1]);const d=process.argv[2];
const open=n=>SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(path.join(d,n))));
(async()=>{for(const n of ['1','2','4']) {
 const x=await open(n);a.equal(x.name,'example.bin');a.deepEqual(Buffer.from(x.data),fs.readFileSync(path.join(d,'original')));
}
for (const n of ['truncated','padding','high','width','crc']) await a.rejects(open(n),/invalid archive|unexpected end/i);
})().catch(e=>{console.error(e);process.exitCode=1;});"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder/"original").write_bytes(raw)
            for width in (1, 2, 4):
                (folder/str(width)).write_bytes(archive_with_layout(raw, layout(raw, width)))
            model = layout(raw, 2)
            (folder/"truncated").write_bytes(archive_with_layout(raw, model[:-1]))
            (folder/"padding").write_bytes(archive_with_layout(raw, model[:-1] + bytes((model[-1] | 128,))))
            (folder/"high").write_bytes(archive_with_layout(raw, model[:5] + b"\xff" + model[6:]))
            (folder/"width").write_bytes(archive_with_layout(raw, model[:4] + b"\x03" + model[5:]))
            wrong_checksum = bytearray(archive_with_layout(raw, model))
            wrong_checksum[12] ^= 1
            (folder/"crc").write_bytes(wrong_checksum)
            subprocess.run(["node", "-e", js, str(decoder), work], check=True)


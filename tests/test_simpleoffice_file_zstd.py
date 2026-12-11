"""Verify explicit opt-in and actual offline decoding with a bounded Zstd frame."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app.simpleoffice_file import HEADER, _pack_with_profile
from app.simpleoffice_file_zstd import MODE, encoder
from tests.test_simpleoffice_file_passes import fixture


class PhasePackZstdTests(unittest.TestCase):
    def test_missing_encoder_keeps_identical_archive(self):
        raw = fixture()
        ordinary, _ = _pack_with_profile(raw, "logger.csv", use_passes=True)
        with patch("app.simpleoffice_file._zstd_encoder", return_value=None):
            selected, profile = _pack_with_profile(raw, "logger.csv", use_passes=True, use_zstd=True)
        self.assertEqual(selected, ordinary)
        self.assertEqual(profile["zstd_measured"], 0)

    def test_missing_encoder_preserves_quantized_candidate(self):
        from tests.test_simpleoffice_file_quantized import fixture as quantized_fixture

        raw = quantized_fixture(65536)
        ordinary, report = _pack_with_profile(raw, "example.bin")
        self.assertIn("Näherung", report["mode"])
        self.assertEqual(ordinary[4], 10)
        with patch("app.simpleoffice_file._zstd_encoder", return_value=None):
            selected, profile = _pack_with_profile(raw, "example.bin", use_zstd=True)
        self.assertEqual(selected, ordinary)
        self.assertEqual(profile["zstd_measured"], 0)

    def test_zstd_binary_and_offline_decoder(self):
        if not encoder() or not shutil.which("node"):
            if os.environ.get("SIMPLEOFFICE_REQUIRE_PHASEPACK_ZSTD") == "1":
                self.fail("zstd and Node required by this job")
            self.skipTest("requires native zstd and Node")
        raw, name = fixture(), "logger.csv"
        ordinary, _ = _pack_with_profile(raw, name, use_passes=True)
        selected, profile = _pack_with_profile(raw, name, use_passes=True, use_zstd=True)
        self.assertNotEqual(ordinary[4], MODE)
        self.assertEqual(selected[4], MODE)
        self.assertLess(len(selected), len(ordinary))
        self.assertEqual(profile["selection"], {
            "phase": "CSV · Feld-Spuren", "round": 1, "packer": "Zstd", "steps": (),
        })
        offset = HEADER.size + len(name)
        src = Path(__file__).resolve().parents[1] / "static/js"
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder/"raw").write_bytes(raw)
            (folder/"good").write_bytes(selected)
            (folder/"extra").write_bytes(selected + selected[offset:])
            frame = bytearray(selected)
            frame[offset + 4] |= 1  # dictionary flag forbidden
            (folder/"dict").write_bytes(frame)
            (folder/"cut").write_bytes(selected[:-1])
            frame = bytearray(selected)
            frame[12] ^= 128
            (folder/"crc").write_bytes(frame)
            js = """const fs=require('node:fs'),path=require('node:path'),a=require('node:assert/strict');
const [js,work]=process.argv.slice(1); globalThis.fzstd=require(path.join(js,'vendor/fzstd-0.1.1.js'));
require(path.join(js,'simpleoffice_file_decoder.js')); const load=n=>new Uint8Array(fs.readFileSync(path.join(work,n)));
(async()=>{const v=await SimpleOfficeFile.unpack(load('good'));
a.equal(v.name,'logger.csv');a.deepEqual(v.data,load('raw'));
for (const n of ['extra','dict','cut','crc']) await a.rejects(SimpleOfficeFile.unpack(load(n)));
})().catch(e=>{console.error(e);process.exit(1);});"""
            subprocess.run(["node", "-e", js, str(src), work], check=True)

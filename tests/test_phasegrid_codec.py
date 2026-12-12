"""Lossless PhaseGrid format coverage without third-party codec dependencies."""
import hashlib
from pathlib import Path
import math
import shutil
import subprocess
import sys
import tempfile
import unittest

from tools import phasegrid_codec as codec


def wave(periods, size=98305):
    noise = hashlib.shake_256(b"noise").digest(size)
    amplitudes = (75,) if len(periods) == 1 else (50, 29)
    return bytes(120 + sum(round(amp * math.sin(2 * math.pi * i / p))
                           for p, amp in zip(periods, amplitudes)) + noise[i] % 5 - 2 for i in range(size))


class PhaseGridTests(unittest.TestCase):
    def test_analysis_trace_reports_real_candidate_sizes_without_changing_archive(self):
        for source in (b"", b"A" * 1024, wave((67, 97), 98305)):
            with self.subTest(length=len(source)):
                rows = []
                archive, profile = codec.pack(source, trace=rows)
                self.assertEqual((archive, profile), codec.pack(source))
                self.assertEqual(source, codec.unpack(archive))
                self.assertEqual(("raw", (), 0, codec.HEADER.size + 1 + len(source)), rows[0])
                self.assertEqual(len(archive), min(size for _, _, _, size in rows))

    def test_two_periodic_tables_and_exact_radix_tail(self):
        for periods in ((257,), (67, 97)):
            with self.subTest(periods=periods):
                expected = wave(periods)
                frame, report = codec.pack(expected)
                self.assertEqual(len(report["periods"]), len(periods))
                self.assertEqual("radix", report["coding"])
                self.assertLess(len(frame), len(expected) // 3)
                self.assertEqual(expected, codec.unpack(frame))

    def test_curve_instruction_is_smaller_than_table_and_exact(self):
        for points in (bytes((128, 135, 128, 121)), bytes((0, 24, 0, 232))):
            with self.subTest(points=points):
                canvas = codec._draw(127, points)
                raw = canvas * 700
                archive, report = codec.pack(raw)
                self.assertEqual((127,), report["periods"])
                self.assertTrue(report["rules"][0][0])
                self.assertEqual(raw, codec.unpack(archive))
                self.assertLess(len(archive), 127)
                wrong = bytearray(archive)
                wrong[codec.HEADER.size + codec.PERIOD.size] = 2
                with self.assertRaises(ValueError):
                    codec.unpack(wrong)

    def test_raw_constant_and_nonaligned_palette(self):
        noise = hashlib.shake_256(b"unseen").digest(8193)
        for data, method in ((b'', 'raw'), (b'z'*4099, 'repeat'), (noise, 'raw'),
                             (bytes(value % 5 for value in noise), 'radix')):
            with self.subTest(method=method):
                frame, report = codec.pack(data)
                self.assertEqual(method, report["coding"])
                self.assertEqual(data, codec.unpack(frame))

    def test_rejects_bad_header_lengths_palette_codes_and_digest(self):
        frame, report = codec.pack(bytes((1, 7, 9))*101)
        altered = bytearray(frame)
        altered[8] ^= 16
        oversized = codec.HEADER.pack(codec.MAGIC, codec.LIMIT+1, bytes(32), 0) + b"\0"
        self.assertEqual(frame[codec.HEADER.size], codec.PALETTE)
        invalid_radix = bytearray(frame)
        invalid_radix[codec.HEADER.size + 1] = 0xff
        for invalid in (frame[:3], b"bad!" + frame[4:], frame[:-1], frame+b"\0",
                        altered, oversized, invalid_radix):
            with self.assertRaises(ValueError):
                codec.unpack(invalid)
        with self.assertRaises(ValueError):
            codec._unpack_symbols(b"\x02\x02\x00\x01\xff", 2)

    @unittest.skipUnless(shutil.which("node"), "requires Node for independent JS decoder")
    def test_cross_language_curve_and_radix_with_digest_validation(self):
        decoder = Path(__file__).resolve().parents[1] / "static/js/phasegrid_decoder.js"
        js = """const fs=require('node:fs'),a=require('node:assert/strict');
require(process.argv[1]);
const archive=new Uint8Array(fs.readFileSync(process.argv[2]));
(async()=>{
  a.deepEqual(Buffer.from(await SimpleOfficePhaseGrid.unpack(archive)),fs.readFileSync(process.argv[3]));
  archive[8]^=1; await a.rejects(SimpleOfficePhaseGrid.unpack(archive));
})().catch(e=>{console.error(e);process.exit(1);});"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for raw in (wave((257,)), wave((67, 97)), codec._draw(127, bytes((0, 24, 0, 232))) * 512):
                archive, _ = codec.pack(raw)
                (folder/"raw").write_bytes(raw)
                (folder/"archive").write_bytes(archive)
                subprocess.run(["node", "-e", js, str(decoder), str(folder/"archive"), str(folder/"raw")], check=True)

    def test_cli_writes_new_files_and_never_replaces(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            data = folder/"input"
            packed = folder/"packed.phasegrid"
            recovered = folder/"output"
            data.write_bytes(wave((257,), 2077))
            command = [sys.executable, "-m", "tools.phasegrid_codec"]
            subprocess.run(command+["pack", str(data), str(packed)], check=True, capture_output=True)
            subprocess.run(command+["unpack", str(packed), str(recovered)], check=True, capture_output=True)
            self.assertEqual(recovered.read_bytes(), data.read_bytes())
            self.assertNotEqual(0, subprocess.run(command+["unpack", str(packed), str(data)],
                                                 capture_output=True, check=False).returncode)

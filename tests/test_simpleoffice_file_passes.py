"""Lossless bounded nested Deflate and HTTP selection."""
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib

from app.simpleoffice_file import HEADER, MAGIC, _pack_with_profile
from app.simpleoffice_file_passes import MODE, _delta, _rounded_planes, candidates
from tools.benchmark_simpleoffice_datalogger_archives import datalogger_fixture


def fixture():
    return datalogger_fixture("Messstation A")


def rounded_fixture(bits):
    # Isolate a compression round on a valid but deliberately stored zlib stream.
    n = 123457
    noise = hashlib.shake_256(b"low bits").digest(n)
    raw = bytes((64 if (i // 47) % 2 else 160) | (value & ((1 << bits) - 1))
                for i, value in enumerate(noise))
    return raw, zlib.compress(raw, 0)


def rounded_archive(raw, frame, name):
    return HEADER.pack(MAGIC, MODE, 0, len(name), len(raw), zlib.crc32(raw)) + name + frame


class ExtraPassTests(unittest.TestCase):
    def test_complete_mode_only_wins_if_smaller(self):
        raw = fixture()
        name = "logger.csv"
        ordinary, old = _pack_with_profile(raw, name)
        archive, report = _pack_with_profile(raw, name, use_passes=True)
        self.assertEqual(11, ordinary[4])
        self.assertEqual(MODE, archive[4])
        self.assertEqual(min(report["sizes"].values()), len(archive))
        self.assertLess(len(archive), len(ordinary))
        self.assertEqual(0, sum("Mehrfachkompression" in x for x in old["sizes"]))
        self.assertEqual(3, sum("Mehrfachkompression" in x for x in report["sizes"]))
        random = hashlib.shake_256(b"random").digest(32768)
        self.assertEqual(_pack_with_profile(random, name)[0], _pack_with_profile(random, name, use_passes=True)[0])

    def test_profile_keeps_phase_provenance_after_wrapping(self):
        raw = fixture()
        ordinary, report = _pack_with_profile(raw, "logger.csv")
        with_passes, extra = _pack_with_profile(raw, "logger.csv", use_passes=True)
        self.assertEqual(report["selection"], {
            "phase": "CSV · Feld-Spuren + Phase adaptiv 4/64 KiB",
            "round": 1, "packer": "Deflate", "steps": (),
        })
        self.assertEqual(extra["selection"], {
            "phase": "CSV · Feld-Spuren", "round": 2, "packer": "Deflate (Z_FILTERED)", "steps": (0,),
        })
        self.assertLess(len(with_passes), len(ordinary))
        _, tiny = _pack_with_profile(b"xyz", "tiny.bin", use_passes=True)
        self.assertEqual(tiny["selection"], {"phase": None, "round": 0, "packer": None, "steps": ()})

    @unittest.skipUnless(shutil.which("node"), "requires Node for real decoder")
    def test_each_depth_and_transform_decode_and_bad_frames_fail(self):
        # A valid zlib stream with frequent resets makes the extra paths
        # deliberately exercise 2/3/4 decoding, regardless of normal selection.
        unit = hashlib.shake_256(b"repeated inner blocks").digest(512)
        raw = unit * 48
        co = zlib.compressobj(6)
        inner = b"".join(co.compress(unit) + co.flush(zlib.Z_FULL_FLUSH) for _ in range(48)) + co.flush()
        self.assertEqual(zlib.decompress(inner), raw)
        name = b"test.bin"
        outer = HEADER.pack(MAGIC, MODE, 0, len(name), len(raw), zlib.crc32(raw)) + name
        steps = bytearray()
        observed = list(candidates(2, inner))
        self.assertEqual([2, 3, 4], [n for n, _ in observed])
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder/"raw").write_bytes(raw)
            for i, transform in enumerate((0, 1, 0)):
                steps.extend(struct.pack(">BI", transform, len(inner)))
                inner = zlib.compress(_delta(inner) if transform else inner, 9)
                frame = bytes((2, i+1)) + steps + inner
                (folder/str(i)).write_bytes(outer + frame)
            for n, changed in {
                "depth": frame[:1] + b"\x04" + frame[2:],
                "nested": bytes((MODE,)) + frame[1:],
                "transform": frame[:2] + b"\x04" + frame[3:],
                "cap": frame[:3] + struct.pack(">I", 4194305) + frame[7:],
                "length": frame[:3] + struct.pack(">I", 24000) + frame[7:],
                "missing": frame[:-3],
            }.items():
                (folder/n).write_bytes(outer + changed)
            bad_crc = bytearray(outer)
            bad_crc[12] ^= 1
            (folder/"crc").write_bytes(bad_crc + frame)
            decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
            js = """const fs=require('node:fs'),path=require('node:path'),a=require('node:assert/strict');
require(process.argv[1]);const d=process.argv[2];const read=n=>fs.readFileSync(path.join(d,n));
const open=n=>SimpleOfficeFile.unpack(new Uint8Array(read(n)));
(async()=>{for(const n of ['0','1','2']){const x=await open(n);a.equal(x.name,'test.bin');
 a.deepEqual(Buffer.from(x.data),read('raw'));}
for(const n of ['depth','nested','transform','cap','length','missing','crc']) await a.rejects(open(n));
})().catch(e=>{console.error(e);process.exitCode=1;});"""
            subprocess.run(["node", "-e", js, str(decoder), work], check=True)


    @unittest.skipUnless(shutil.which("node"), "requires Node for real decoder")
    def test_rounding_with_both_remainder_widths_wins_and_decodes_exactly(self):
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = """const fs=require('node:fs'),path=require('node:path'),a=require('node:assert/strict');
require(process.argv[1]);const d=process.argv[2];const read=n=>fs.readFileSync(path.join(d,n));
const open=n=>SimpleOfficeFile.unpack(new Uint8Array(read(n)));
(async()=>{for(const n of ['2','3','4']) a.deepEqual(Buffer.from((await open(n)).data),read('raw'));
for(const n of ['truncated','invalid-coarse','invalid-padding']) await a.rejects(open(n));
})().catch(e=>{console.error(e);process.exitCode=1;});"""
        for bits, transform in ((2, 2), (4, 3)):
            with self.subTest(bits=bits), tempfile.TemporaryDirectory() as work:
                raw, inner = rounded_fixture(bits)
                baseline = dict(candidates(2, inner, try_rounded=False))
                best = dict(candidates(2, inner))
                self.assertEqual(transform, best[2][2])
                self.assertLess(len(best[2]), len(baseline[2]))
                folder = Path(work)
                (folder / "raw").write_bytes(raw)
                for depth, frame in best.items():
                    self.assertLessEqual(len(frame), len(baseline[depth]))
                    (folder / str(depth)).write_bytes(rounded_archive(raw, frame, b"example.bin"))
                plane = _rounded_planes(inner + b"x", bits)
                self.assertNotEqual(0, len(inner + b"x") % (8 // bits))
                for name, corrupted in {
                    "truncated": plane[:-1],
                    "invalid-coarse": bytes((plane[0] | 1,)) + plane[1:],
                    "invalid-padding": plane[:-1] + bytes((plane[-1] | 128,)),
                }.items():
                    frame = struct.pack(">BBBI", 2, 1, transform, len(inner) + 1) + zlib.compress(corrupted)
                    (folder / name).write_bytes(rounded_archive(raw, frame, b"example.bin"))
                subprocess.run(["node", "-e", js, str(decoder), work], check=True)

    @unittest.skipUnless(shutil.which("node"), "requires Node for real decoder")
    def test_selects_first_pass_for_final_archive_size(self):
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = """const fs=require('node:fs'),a=require('node:assert/strict');
require(process.argv[1]);
SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(process.argv[2]))).then(x=>{
 a.equal(x.name,'logger.csv'); a.deepEqual(Buffer.from(x.data),fs.readFileSync(process.argv[3]));
}).catch(e=>{console.error(e);process.exitCode=1;});"""
        for label in ("Messstation A", 'Mini-Station, "Innenraum"\r\nAnbau'):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as work:
                name = "logger.csv"
                raw = datalogger_fixture(label)
                ordinary, previous = _pack_with_profile(raw, name)
                archive, report = _pack_with_profile(raw, name, use_passes=True)
                self.assertEqual(11, ordinary[4])
                self.assertNotIn("CSV-Feldspuren mit Deflate-Filter", previous["sizes"])
                self.assertEqual(MODE, archive[4])
                self.assertTrue(report["mode"].startswith("CSV-Feldspuren mit Deflate-Filter"))
                self.assertLess(len(archive), min(size for key, size in report["sizes"].items()
                                                 if "Deflate-Filter" not in key))
                folder = Path(work)
                (folder / "raw").write_bytes(raw)
                for candidate in (ordinary, archive):
                    (folder / "archive").write_bytes(candidate)
                    subprocess.run(["node", "-e", js, str(decoder), str(folder / "archive"),
                                    str(folder / "raw")], check=True)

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
from app.simpleoffice_file_passes import MODE, _delta, candidates
from tools.benchmark_simpleoffice_datalogger_archives import datalogger_fixture


def fixture():
    return datalogger_fixture("Messstation A")


class ExtraPassTests(unittest.TestCase):
    def test_complete_mode_only_wins_if_smaller(self):
        raw = fixture()
        name = "logger.csv"
        ordinary, old = _pack_with_profile(raw, name)
        archive, report = _pack_with_profile(raw, name, use_passes=True)
        self.assertNotEqual(MODE, ordinary[4])
        self.assertEqual(MODE, archive[4])
        self.assertEqual(min(report["sizes"].values()), len(archive))
        self.assertLess(len(archive), len(ordinary))
        self.assertEqual(0, sum("Mehrfachkompression" in x for x in old["sizes"]))
        self.assertEqual(3, sum("Mehrfachkompression" in x for x in report["sizes"]))
        random = hashlib.shake_256(b"random").digest(32768)
        self.assertEqual(_pack_with_profile(random, name)[0], _pack_with_profile(random, name, use_passes=True)[0])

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
                "transform": frame[:2] + b"\x02" + frame[3:],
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


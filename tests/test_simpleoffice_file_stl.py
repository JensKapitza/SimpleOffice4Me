"""Binary STL models are selected by actual bytes and decoded offline."""
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib

from app.simpleoffice_file import HEADER, MAGIC, _pack_with_profile
from app.simpleoffice_file_stl import facets, variants
from app.simpleoffice_file_structures import identify

ROOT = Path(__file__).resolve().parents[1]


def fixture(count=1800):
    vertices = [hashlib.shake_256(str(i).encode()).digest(12) for i in range(count + 2)]
    out = bytearray(b"solid binary header".ljust(80, b"\x00") + struct.pack("<I", count))
    for i in range(count):
        out.extend(vertices[i % 12] + vertices[i] + vertices[i + 1] + vertices[i + 2])
        out.extend(struct.pack("<H", i % 23))
    return bytes(out)


def archive_for(raw, model):
    name = b"mesh.stl"
    return HEADER.pack(MAGIC, 10, 0, len(name), len(raw), zlib.crc32(raw)) + name + zlib.compress(model)


class STLPhaseTests(unittest.TestCase):
    def test_exact_record_count_required_with_filename_hint(self):
        raw = fixture(12)
        self.assertEqual(facets(raw), 12)
        self.assertEqual(identify(raw, "mesh.STL"), ("STL", None))
        self.assertNotEqual(identify(raw, "other.dat")[0], "STL")
        self.assertNotEqual(identify(raw[:-1], "mesh.stl")[0], "STL")
        self.assertNotEqual(identify(raw + b"\0", "mesh.stl")[0], "STL")
        self.assertNotEqual(identify(b"solid mesh\nendsolid mesh\n", "ascii.stl")[0], "STL")

    def test_candidate_trial_uses_smallest_complete_archive(self):
        raw = fixture()
        archive, info = _pack_with_profile(raw, "mesh.stl")
        self.assertEqual(info["source_type"], "STL")
        self.assertTrue(info["mode"].startswith("STL · Eckpunkttabelle"))
        self.assertIn("STL · Eckpunkttabelle + Byte-Spuren + Deflate", info["sizes"])
        self.assertEqual(len(archive), min(info["sizes"].values()))
        self.assertLess(len(archive), info["sizes"]["Deflate ohne Strukturmodell · stark"])
        seed = hashlib.shake_256(b"all facets unrelated")
        data = b"unrelated".ljust(80, b"\0") + struct.pack("<I", 80) + seed.digest(80 * 50)
        _, unrelated = _pack_with_profile(data, "unrelated.stl")
        self.assertFalse(unrelated["mode"].startswith("STL ·"))

    @unittest.skipUnless(shutil.which("node"), "requires Node for real offline decoder")
    def test_both_layouts_restore_full_stl(self):
        raw = fixture()
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder / "raw").write_bytes(raw)
            for i, (_, model) in enumerate(variants(raw)):
                (folder / f"{i}.spp").write_bytes(archive_for(raw, model))
            (folder / "actual.spp").write_bytes(_pack_with_profile(raw, "mesh.stl")[0])
            js = """const fs=require('node:fs'),path=require('node:path');
const assert=require('node:assert/strict');require(process.argv[1]);
const root=process.argv[2], expected=fs.readFileSync(path.join(root,'raw'));
(async()=>{for(const n of ['0','1','actual']){
const a=fs.readFileSync(path.join(root,n+'.spp'));
const b=await SimpleOfficeFile.unpack(new Uint8Array(a));
assert.deepEqual(Buffer.from(b.data),expected);}})().catch(e=>{console.error(e);process.exitCode=1;});"""
            subprocess.run(["node", "-e", js, str(ROOT / "static/js/simpleoffice_file_decoder.js"),
                            str(folder)], check=True)

"""PLY recognition reuses the established exact GRID reconstruction."""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

from app.simpleoffice_file import _pack_with_profile, compare
from app.simpleoffice_file_structures import Grid, identify

ROOT = Path(__file__).resolve().parents[1]


def fixture(count=2400, endian="<"):
    endian_name = "little" if endian == "<" else "big"
    prefix = (f"ply\r\nformat binary_{endian_name}_endian 1.0\r\n"
              f"comment Coordinates and all original bytes stay intact\r\nelement vertex {count}\r\n"
              "property float x\r\nproperty float y\r\nproperty float z\r\nproperty uchar tag\r\n"
              "element face 2\r\nproperty list uchar int vertex_indices\r\nend_header\r\n").encode()
    points = b"".join(struct.pack(endian + "fffB", i / 32, (i % 193) / 8, (i // 193) / 4, i % 47)
                      for i in range(count))
    return prefix + points + struct.pack(endian + "BiiiBiii", 3, 0, 1, 2, 3, 2, 3, 5)


class PLYPhaseTests(unittest.TestCase):
    def test_only_first_contiguous_scalar_vertex_table(self):
        raw = fixture()
        name, grid = identify(raw)
        self.assertEqual(name, "PLY")
        self.assertEqual(grid, Grid(raw.index(b"end_header\r\n") + 12, 1, 2400, 2400 * 13, 13))
        for bad in (raw.replace(b"property float x", b"property list uchar float x", 1),
                    raw.replace(b"element vertex 2400", b"element edge 2400", 1),
                    raw.replace(b"element vertex 2400", b"element vertex 9999999", 1),
                    raw[:500], raw.replace(b"comment Coordinates", b"comment " + b"a"*4096, 1)):
            self.assertEqual(identify(bad), ("PLY", None))
        ascii_ply = b"ply\nformat ascii 1.0\nelement vertex 2\nproperty float x\nend_header\n2\n3\n"
        self.assertEqual(identify(ascii_ply), ("UTF-8-Text", None))

    @unittest.skipUnless(shutil.which("node"), "requires Node for real offline decoder")
    def test_both_endiannesses_restore_all_data(self):
        js = """const fs=require('node:fs');require(process.argv[1]);
SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(process.argv[2]))).then(({data,name})=>{
  const assert=require('node:assert/strict');
  assert.equal(name,'mesh.ply');assert.deepEqual(Buffer.from(data),fs.readFileSync(process.argv[3]));
}).catch(e=>{console.error(e);process.exitCode=1;});"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for endian in ("<", ">"):
                with self.subTest(endian=endian):
                    original = fixture(endian=endian)
                    arc, info = _pack_with_profile(original, "mesh.ply")
                    self.assertTrue(info["mode"].startswith("PLY · "), info["mode"])
                    self.assertEqual(len(arc), min(info["sizes"].values()))
                    self.assertLess(len(arc), info["sizes"]["Deflate ohne Strukturmodell · stark"])
                    (folder/"archive").write_bytes(arc)
                    (folder/"raw").write_bytes(original)
                    subprocess.run(["node", "-e", js, str(ROOT/"static/js/simpleoffice_file_decoder.js"),
                                    str(folder/"archive"), str(folder/"raw")], check=True)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_REQUIRE_7Z") == "1", "benchmark CI profile")
    def test_exact_7z_benchmark_at_one_mib(self):
        raw = fixture(82_000)
        report = {}
        result = {name: (size, ms) for name, size, ms in compare(raw, "mesh.ply", phase_profile=report)}
        self.assertGreater(len(raw), 1 << 20)
        self.assertEqual(report["source_type"], "PLY")
        self.assertTrue(any(label.startswith("PLY · ") for label in report["sizes"]))
        for key in ("7z LZMA2 · schnell", "7z LZMA2 · klein"):
            self.assertIsNotNone(result[key][0])
        print("PLY profiles", len(raw), report["mode"], report["sizes"], result, flush=True)

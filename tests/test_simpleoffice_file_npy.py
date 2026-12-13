"""Verify lossless, conservative NPY recognition without a NumPy dependency."""
import hashlib
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

from app.simpleoffice_file import _pack_with_profile
from app.simpleoffice_file_structures import Grid, identify


def fixture(dtype, shape, raw, *, fortran=False, version=1):
    header = f"{{'descr': '{dtype}', 'fortran_order': {fortran}, 'shape': {shape!r}, }}".encode("ascii")
    prefix = 10 if version == 1 else 12
    header += b" " * (-(prefix + len(header) + 1) % 64) + b"\n"
    return b"\x93NUMPY" + bytes((version, 0)) + len(header).to_bytes(prefix - 8, "little") + header + raw


def raster_fixture():
    # Vary in both physical directions, using genuine big-endian integers.
    values = b"".join(struct.pack(">h", (r * 11 + c * 3) % 32000)
                      for r in range(128) for c in range(256))
    return fixture(">i2", (128, 256), values)


class NPYPhaseTests(unittest.TestCase):
    def test_only_bounded_contiguous_primitive_layouts(self):
        for version in (1, 2, 3):
            for fortran, rows, cols in ((False, 3, 32), (True, 32, 3)):
                raw = fixture(">i2", (3, 32), bytes(range(192)), version=version, fortran=fortran)
                with self.subTest(version=version, fortran=fortran):
                    self.assertEqual(("NPY", Grid(len(raw) - 192, rows, cols, cols * 2, 2)), identify(raw))
                    self.assertEqual(("NPY", None), identify(raw[:-1]))
                    self.assertEqual(("NPY", None), identify(raw + b"\0"))
        values = bytes(range(96))
        a = fixture("|u1", (96,), values)
        self.assertEqual(("NPY", Grid(len(a) - 96, 1, 96, 96, 1)), identify(a))
        for bad in (fixture("|O", (96,), values), fixture("|V1", (96,), values),
                    fixture("<f1", (96,), values), fixture("|u2", (48,), values),
                    fixture("|u1", (3, 4, 8), values), fixture("|u1", (999999999,), values),
                    a[:8]+b"\xff\xff"+a[10:], a[:8], a[:6]+b"\x04\0"+a[8:],
                    a.replace(b"'shape'",b"'other'"), a.replace(b"96,",b" 0,")):
            self.assertEqual(("NPY", None), identify(bad))

    @unittest.skipUnless(shutil.which("node"), "requires Node to check the unchanged offline decoder")
    def test_smallest_archive_wins_and_exact_original_is_restored(self):
        raw = raster_fixture()
        archive, stats = _pack_with_profile(raw, "array.npy")
        self.assertIn("NPY ·", stats["mode"])
        self.assertEqual(archive[4], 10)
        self.assertEqual(min(stats["sizes"].values()), len(archive))
        decoder = Path(__file__).resolve().parents[1] / "static/js/simpleoffice_file_decoder.js"
        js = """const fs=require('node:fs'), a=require('node:assert/strict');require(process.argv[1]);
SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(process.argv[2]))).then(x=>{
a.equal(x.name,'array.npy');a.deepEqual(Buffer.from(x.data),fs.readFileSync(process.argv[3]));
}).catch(e=>{console.error(e);process.exitCode=1;});"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder/"in").write_bytes(raw)
            (folder/"archive").write_bytes(archive)
            subprocess.run(["node", "-e", js, str(decoder), str(folder/"archive"), str(folder/"in")], check=True)

    def test_unrelated_values_keep_an_existing_fallback(self):
        raw = fixture("<f4", (96, 64), hashlib.shake_256(b"raw sample bits").digest(4 * 6144))
        archive, stats = _pack_with_profile(raw, "array.npy")
        previous, _ = _pack_with_profile(raw, "array.npy", use_structure=False)
        self.assertEqual("NPY", stats["source_type"])
        self.assertNotEqual(10, archive[4])
        self.assertLessEqual(stats["structure_gain"], 0)
        self.assertLessEqual(len(archive), len(previous))
        self.assertEqual(min(stats["sizes"].values()), len(archive))

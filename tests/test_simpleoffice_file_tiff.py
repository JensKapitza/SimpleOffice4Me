"""Reversible TIFF selection reuses the established offline GRID decoder."""
import io
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image, TiffImagePlugin

from app.simpleoffice_file import _pack_with_profile
from app.simpleoffice_file_structures import Grid, identify

ROOT = Path(__file__).resolve().parents[1]


def fixture(compression="raw", *, multi=False):
    with Image.open(ROOT / "static/icons/simpleoffice-documentation-logo.png") as original:
        rgb = original.convert("RGB").resize((900, 700))
    info = TiffImagePlugin.ImageFileDirectory_v2()
    info[270] = "PhasePack test, derived open repository fixture"
    info[305] = "Pillow"
    archive = io.BytesIO()
    pages = {"save_all": True, "append_images": [rgb.copy()]} if multi else {}
    rgb.save(archive, format="TIFF", compression=compression, tiffinfo=info, **pages)
    return archive.getvalue()


def grayscale(endian):
    entries = [(256, 8), (257, 8), (258, 8), (259, 1), (262, 1), (273, 8 + 6 + 12 * 9),
               (277, 1), (278, 8), (279, 64)]
    raw = b"II" if endian == "<" else b"MM"
    raw += struct.pack(endian + "HIH", 42, 8, len(entries))
    for key, value in entries:
        raw += struct.pack(endian + "HHIH", key, 3, 1, value) + b"\0\0"
    return raw + b"\0" * 4 + bytes(range(64)) + b"untouched metadata"


class TIFFPhaseTests(unittest.TestCase):
    def test_endian_and_unsupported_or_truncated_layouts(self):
        for endian in ("<", ">"):
            raw = grayscale(endian)
            self.assertEqual(identify(raw), ("TIFF", Grid(122, 8, 8, 8, 1)))
            self.assertEqual(identify(raw[:150]), ("TIFF", None))
            self.assertEqual(identify(raw[:4] + struct.pack(endian + "I", 0xffffffff) + raw[8:]), ("TIFF", None))
        self.assertEqual(identify(fixture("tiff_adobe_deflate")), ("TIFF", None))
        self.assertEqual(identify(fixture(multi=True)), ("TIFF", None))

    @unittest.skipUnless(shutil.which("node"), "requires Node for real offline decoder")
    def test_rgb_phase_wins_and_returns_the_exact_tiff(self):
        raw = fixture()
        name = "tiff-rgb.tif"
        archive, stats = _pack_with_profile(raw, name)
        self.assertIn("TIFF · ", stats["mode"])
        self.assertLess(len(archive), stats["sizes"]["Deflate ohne Strukturmodell · stark"])
        js = """const fs=require('node:fs'); require(process.argv[1]);
SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(process.argv[2]))).then(({data}) =>
 require('node:assert/strict').deepEqual(Buffer.from(data),fs.readFileSync(process.argv[3])))
 .catch(e=>{console.error(e);process.exitCode=1})"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder / "archive").write_bytes(archive)
            (folder / "raw").write_bytes(raw)
            subprocess.run(["node", "-e", js, str(ROOT / "static/js/simpleoffice_file_decoder.js"),
                            str(folder / "archive"), str(folder / "raw")], check=True)

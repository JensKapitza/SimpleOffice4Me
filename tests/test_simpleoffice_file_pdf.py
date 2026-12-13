"""Lossless PDF LZW selection and independent decoding."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zlib

from app.simpleoffice_file import HEADER, MAGIC, _pack_with_profile, _pdf_candidates
from app.simpleoffice_file_pdf import variants

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "libs/jbig2enc/fcd14492.pdf"


def _small_pdf():
    codes = [256, *([65] * 71), 257]
    value = 0
    for code in codes:
        value = (value << 9) | code
    pad = (-len(codes) * 9) % 8
    payload = ((value << pad) | 3).to_bytes((len(codes) * 9 + pad) // 8, "big") + b"\x00post"
    return (b"%PDF-1.1\n1 0 obj\n<< /Filter /LZWDecode /Length " + str(len(payload)).encode()
            + b" >>\nstream\n" + payload + b"\nendstream\nendobj\n%%EOF\n")


def _archive(data, mode, payload):
    return HEADER.pack(MAGIC, mode, 0, 5, len(data), zlib.crc32(data)) + b"x.pdf" + payload


class SimpleOfficePdfCodecTests(unittest.TestCase):
    def test_analysis_keeps_normal_archive_if_pdf_layouts_lose(self):
        pdf = _small_pdf()
        archive, profile = _pack_with_profile(pdf, "x.pdf")
        self.assertIn("PDF LZW-Bitebenen + Deflate", profile["sizes"])
        self.assertLess(profile["pdf_gain"], 0)
        self.assertLess(0, archive[4])
        self.assertLess(archive[4], 8)
        self.assertEqual(len(archive), min(profile["sizes"].values()))

    def test_unsupported_pdf_dictionary_and_other_file_are_not_rewritten(self):
        source = _small_pdf()
        cases = (
            b"no PDF\n" + source,
            source.replace(b"/Length ", b"/DecodeParms << /EarlyChange 0 >> /Length "),
            source.replace(b"/Length ", b"/Length 9 0 R /Dummy "),
            source.replace(b"endstream", b"unrecognized marker"),
            source.replace(b"/LZWDecode", b"/FlateDecode"),
        )
        for data in cases:
            with self.subTest(data=data[:70]):
                self.assertEqual([], list(variants(data)))

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript decoder regression")
    def test_real_pdf_selects_bit_planes_and_all_candidates_decode(self):
        source = FIXTURE.read_bytes()
        archive, profile = _pack_with_profile(source, "fcd14492.pdf")
        self.assertEqual(8, archive[4])
        self.assertEqual("PDF LZW-Bitebenen + Deflate", profile["mode"])
        self.assertEqual(len(archive), min(profile["sizes"].values()))
        self.assertGreater(profile["pdf_gain"], 15000)
        options = _pdf_candidates(source, use_generators=True)
        self.assertEqual({8, 9}, {mode for mode, _, _ in options})
        bad_layout = bytearray(next(layout for kind, layout in variants(source) if kind == 2))
        bad_layout[11] = 0
        bad_mode9 = next(bytearray(payload) for mode, payload, _ in options if mode == 9)
        bad_mode9[4] = 2
        js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
require(process.argv[1]);
(async () => {
  const expected = fs.readFileSync(process.argv[2]);
  const count = Number(process.argv[3]);
  for (const [index, path] of process.argv.slice(4).entries()) {
    const input = new Uint8Array(fs.readFileSync(path));
    if (index >= count) await assert.rejects(() => SimpleOfficeFile.unpack(input));
    else assert.deepEqual(Buffer.from((await SimpleOfficeFile.unpack(input)).data), expected);
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        valid = [archive, *(_archive(source, key, payload) for key, payload, _ in options)]
        bad = [_archive(source, 8, zlib.compress(bad_layout)), _archive(source, 9, bad_mode9)]
        with tempfile.TemporaryDirectory() as work:
            archives = []
            for index, content in enumerate(valid + bad):
                out = Path(work) / f"{index}.simpleoffice-phasepack"
                out.write_bytes(content)
                archives.append(str(out))
            subprocess.run(
                ["node", "-e", js, str(ROOT / "static/js/simpleoffice_file_decoder.js"),
                 str(FIXTURE), str(len(valid)), *archives], timeout=30, check=True
            )

"""Format detection, reversible predictors and whole-archive selection."""
from pathlib import Path
import math
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib

from app.simpleoffice_file import _pack_with_profile, HEADER, MAGIC, _strong_deflate
from app.simpleoffice_file_structures import identify, variants

ROOT = Path(__file__).resolve().parents[1]


def _audio(large=False):
    n = 262144 if large else 4096
    raw_le = bytearray()
    for i in range(n):
        values = (round(15000 * math.sin(i / 83) + 6000 * math.sin(i / 293)),
                  round(18000 * math.sin(i / 97) + 7500 * math.sin(i / 193)))
        raw_le.extend(struct.pack("<hh", *values))
    fmt = b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16)
    wav = b"WAVE" + fmt + b"JUNK\x01\0\0\0AZ" + b"data" + struct.pack("<I", len(raw_le)) + raw_le
    samples = b"".join(struct.pack(">h", s) for (s,) in struct.iter_unpack("<h", raw_le))
    comm = struct.pack(">hIh", 2, n, 16) + bytes.fromhex("400eac44000000000000")
    aiff = (b"AIFFCOMM" + struct.pack(">I", len(comm)) + comm + b"SSND"
            + struct.pack(">III", len(samples) + 11, 3, 0) + b"abc" + samples)
    return b"RIFF" + struct.pack("<I", len(wav)) + wav + b"tail", b"FORM" + struct.pack(">I", len(aiff)) + aiff


def _images():
    width, height = 127, 65
    pixels = b"".join(bytes(((x * 2 + y) & 255, (x + 2 * y) & 255, (x + y) & 255))
                      for y in range(height) for x in range(width))
    stride = (width * 3 + 3) & ~3
    with_padding = b"".join(pixels[i:i + width * 3] + b"PAD" for i in range(0, len(pixels), width * 3))
    bmp = (b"BM" + struct.pack("<IHHI", 54 + len(with_padding), 0, 0, 54)
           + struct.pack("<IiiHHIIIIII", 40, width, -height, 1, 24, 0, stride * height, 0, 0, 0, 0)
           + with_padding + b"tail")
    pgm = (f"P5\r\n# test comment\r\n{width} {height}\r\n65535\r\n".encode()
           + b"".join(struct.pack(">H", (i * 13 + i // width) & 65535) for i in range(width * height)))
    ppm = f"P6\n{width} {height}\n255\n".encode() + pixels
    return bmp, pgm, ppm


def structure_fixtures():
    wav, aiff = _audio()
    for name, kind, data in zip(("beat.wav", "beat.aiff", "chart.bmp", "photo.pgm", "photo.ppm"),
                                ("WAV", "AIFF", "BMP", "PGM", "PPM"), (wav, aiff, *_images())):
        yield name, kind, data
    yield "u16.txt", "UTF-16", b"\xff\xfe" + ("Hallo Welt 123 ÄÖß\r\n" * 50).encode("utf-16-le")
    yield "u32.txt", "UTF-32", b"\0\0\xfe\xff" + ("Messen µ ☀\n" * 50).encode("utf-32-be")
    yield "s.csv", "CSV", b"name,age,city\r\n" + b"".join(f"Jörg,12{i:04d},Köln\r\n".encode() for i in range(50))
    yield "s.tsv", "TSV", ("Jörg\t427\tKöln\n" * 30).encode()
    yield "s.json", "JSON/JSONL", ("{\"v\":123,\"c\":\"Köln\"}\n" * 30).encode()
    yield "s.svg", "XML/HTML/SVG", ("<svg><text>Köln</text></svg>\n" * 30).encode()


def _archive(data, layout):
    return HEADER.pack(MAGIC, 10, 0, 5, len(data), zlib.crc32(data)) + b"x.bin" + _strong_deflate(layout)


class FormatStructureTests(unittest.TestCase):
    def test_detects_compressed_containers_without_rewriting(self):
        for magic, kind in ((b"\x89PNG\r\n\x1a\n", "PNG"), (b"PK\x03\x04", "ZIP/Office"),
                            (b"\x1f\x8b\x08", "GZIP"), (b"%PDF-", "PDF")):
            data = magic + b"a" * 768
            self.assertEqual((kind, None), identify(data))
            self.assertEqual([], list(variants(data, *identify(data))))
        for data in (b"RIFF\xff\xff\xff\xffWAVE", b"BM" + b"\x00" * 61,
                     b"P5\n" + b" " * 2048):
            self.assertEqual([], list(variants(data, *identify(data))))

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript decoder regression")
    def test_all_structures_and_rejected_layouts_in_offline_js(self):
        js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
require(process.argv[1]);
(async () => {
  const root = process.argv[2];
  for (const [original, good, bad] of JSON.parse(fs.readFileSync(path.join(root, 'manifest.json')))) {
    const expected = fs.readFileSync(path.join(root, original));
    for (const f of good) {
      const file = new Uint8Array(fs.readFileSync(path.join(root, f)));
      assert.deepEqual(Buffer.from((await SimpleOfficeFile.unpack(file)).data), expected);
    }
    for (const f of bad) await assert.rejects(() =>
      SimpleOfficeFile.unpack(new Uint8Array(fs.readFileSync(path.join(root, f)))));
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        import json

        wins = set()
        manifest = []
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for name, kind, data in structure_fixtures():
                with self.subTest(name=name):
                    self.assertEqual(kind, identify(data)[0])
                    layouts = list(variants(data, *identify(data)))
                    self.assertTrue(layouts)
                    best, stats = _pack_with_profile(data, name)
                    self.assertEqual(len(best), min(stats["sizes"].values()))
                    if best[4] == 10:
                        self.assertGreater(stats["structure_gain"], 0)
                        wins.add(kind)
                    self.assertEqual(stats["source_type"], kind)
                    guarded = bytearray(layouts[0][1])
                    if guarded[:4] == b"GRID":
                        guarded[12:16] = b"\xff" * 4
                    else:
                        guarded[8] = 0xff
                    files = [best, *(_archive(data, buf) for _, buf in layouts), _archive(data, guarded)]
                    names = []
                    for i, packed in enumerate(files):
                        dest = f"{name}-{i}.simpleoffice-phasepack"
                        (folder / dest).write_bytes(packed)
                        names.append(dest)
                    (folder / name).write_bytes(data)
                    manifest.append((name, names[:-1], names[-1:]))
            (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            subprocess.run(["node", "-e", js, str(ROOT / "static/js/simpleoffice_file_decoder.js"), str(folder)],
                           check=True, timeout=30)
        self.assertIn("WAV", wins)
        self.assertTrue(wins & {"BMP", "PGM", "PPM"})

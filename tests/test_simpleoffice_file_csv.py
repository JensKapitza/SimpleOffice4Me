"""Preserve original quoted cells while optimizing SimpleOffice's CSV export."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from app.simpleoffice_file import _pack_with_profile
from app.simpleoffice_file_structures import _csv_rows, identify, variants
from tools.benchmark_simpleoffice_datalogger_archives import SAMPLES, datalogger_fixture

ROOT = Path(__file__).resolve().parents[1]


class PhasePackCsvTests(unittest.TestCase):
    def test_scanner_keeps_quotes_and_line_endings_in_raw_cells(self):
        data = b'a,b,c\r\n"a""b","a\r\n;c",x\r\n"c",d,'
        self.assertEqual(list(_csv_rows(data, 44)), [
            ([b"a", b"b", b"c\r"], True),
            ([b'"a""b"', b'"a\r\n;c"', b"x\r"], True),
            ([b'"c"', b"d", b""], False),
        ])

    def test_format_probe_can_end_inside_a_quoted_cell(self):
        for sep, kind in ((b",", "CSV"), (b";", "CSV"), (b"\t", "TSV")):
            with self.subTest(sep=sep):
                prefix = (sep.join((b"a", b"b", b"c")) + b"\r\n") * 3
                data = prefix + b'"' + b"x" * 5000 + b'\r\n"' + sep + b"y" + sep + b"z\r\n"
                self.assertEqual(identify(data)[0], kind)
                self.assertIn("Feld-Spuren", [name for name, _ in variants(data, *identify(data))])
                invalid = prefix + b'"' + b"x" * 5000
                self.assertNotIn("Feld-Spuren", [name for name, _ in variants(invalid, *identify(invalid))])

    def test_format_probe_can_end_between_cr_and_lf(self):
        for sep, kind in ((b",", "CSV"), (b"\t", "TSV")):
            with self.subTest(sep=sep):
                prefix = (sep.join((b"a", b"b", b"c")) + b"\r\n") * 3
                start = prefix + b"a" + sep + b"b" + sep
                data = start + b"x" * (4095 - len(start)) + b"\r\n"
                self.assertEqual(identify(data)[0], kind)
                self.assertIn("Feld-Spuren", [name for name, _ in variants(data, *identify(data))])

    def test_probe_still_needs_three_complete_rows_and_valid_full_input(self):
        self.assertEqual(identify(b'a,b,c\r\n' * 3 + b'"bad')[0], "UTF-8-Text")
        data = b'a,b,c\r\n' * 2 + b'"' + b"x" * 5000 + b'",y,z'
        self.assertEqual(identify(data)[0], "UTF-8-Text")

    def test_malformed_and_ragged_files_fall_back_without_forcing_columns(self):
        start = b'a,b,c\r\n' * 24
        for tail in (b'"unterminated', b'"x"unexpected,y,z', b'x"y,y,z', b'a,b\r\n', b'raw\rCR,b,c'):
            with self.subTest(tail=tail):
                data = start + tail
                offered = list(variants(data, *identify(data)))
                self.assertNotIn("Feld-Spuren", [name for name, _ in offered])
                archive, profile = _pack_with_profile(data, "export.csv")
                self.assertEqual(len(archive), min(profile["sizes"].values()))

    @unittest.skipUnless(shutil.which("node"), "Node is required for JavaScript decoder regression")
    def test_exact_datalogger_exports_profit_from_quote_aware_columns(self):
        js = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
require(process.argv[1]);
(async () => {
  const packed = new Uint8Array(fs.readFileSync(process.argv[2]));
  const {data} = await SimpleOfficeFile.unpack(packed);
  assert.deepEqual(Buffer.from(data), fs.readFileSync(process.argv[3]));
})().catch(err => { console.error(err); process.exitCode = 1; });
"""
        decoder = ROOT / "static/js/simpleoffice_file_decoder.js"
        with tempfile.TemporaryDirectory() as work:
            for filename, label in SAMPLES:
                with self.subTest(filename=filename):
                    data = datalogger_fixture(label)
                    self.assertGreater(len(data), 1 << 20)
                    packed, profile = _pack_with_profile(data, filename, use_column_phases=False)
                    self.assertEqual(10, packed[4])
                    self.assertEqual("CSV · Feld-Spuren + Deflate", profile["mode"])
                    self.assertGreater(profile["structure_gain"], 1000)
                    original, archive = Path(work) / filename, Path(work) / (filename + ".simpleoffice-phasepack")
                    original.write_bytes(data)
                    archive.write_bytes(packed)
                    subprocess.run(["node", "-e", js, str(decoder), str(archive), str(original)],
                                   check=True, timeout=15)

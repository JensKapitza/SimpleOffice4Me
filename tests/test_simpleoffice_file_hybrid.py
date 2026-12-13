"""Lossless layered CSV phase selection and prior decoder compatibility."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from app.simpleoffice_file import _pack_with_profile, compare
from tools.benchmark_simpleoffice_datalogger_archives import datalogger_fixture

ROOT = Path(__file__).resolve().parents[1]


def fixture():
    source = b"Mini-Station Innenraum"
    rows = datalogger_fixture(source.decode()).splitlines(keepends=True)
    for i in range(1, len(rows)):
        values = b'"Mini-Station, ""Innenraum""\r\nAnbau' + (b'a' * 5000 if i == 4 else b'') + b'"'
        rows[i] = rows[i].replace(source, values)
    return b"".join(rows)


class LayeredCSVTests(unittest.TestCase):
    def test_short_and_non_csv_keep_existing_archive_bytes(self):
        for name, raw in (("umlaut.csv", b"a,b,c\r\n" * 50), ("words.txt", b"alpha-01; beta-10\n" * 5000)):
            with self.subTest(name=name):
                current, stats = _pack_with_profile(raw, name)
                previous, _ = _pack_with_profile(raw, name, use_column_phases=False)
                self.assertEqual(current, previous)
                self.assertFalse(any("Feld-Spuren + Phase" in x for x in stats["sizes"]))

    @unittest.skipUnless(shutil.which("node"), "requires Node for real offline decoder")
    def test_hybrid_csv_selects_smallest_archive_and_restores_original(self):
        raw = fixture()
        name = "Datenlogger-Prüfung.csv"
        before, _ = _pack_with_profile(raw, name, use_column_phases=False)
        after, profile = _pack_with_profile(raw, name)
        self.assertEqual(10, before[4])
        self.assertEqual(11, after[4])
        self.assertEqual(min(profile["sizes"].values()), len(after))
        self.assertLess(len(after), len(before))
        self.assertIn("CSV · Feld-Spuren + Phase 64 KiB + Deflate", profile["sizes"])
        self.assertEqual("CSV · Feld-Spuren + Phase adaptiv 4/64 KiB + Deflate", profile["mode"])

        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder/"old").write_bytes(before)
            (folder/"new").write_bytes(after)
            (folder/"original").write_bytes(raw)
            js = """const fs=require('node:fs'),path=require('node:path');
const assert=require('node:assert/strict');require(process.argv[1]);
const root=process.argv[2], expected=fs.readFileSync(path.join(root,'original'));
(async()=>{for(const n of ['old','new']){
  const a=fs.readFileSync(path.join(root,n));
  const b=await SimpleOfficeFile.unpack(new Uint8Array(a));
  assert.deepEqual(Buffer.from(b.data),expected);
  assert.equal(b.name,'Datenlogger-Prüfung.csv');
}})().catch(e=>{console.error(e);process.exitCode=1;});"""
            subprocess.run(["node", "-e", js, str(ROOT/"static/js/simpleoffice_file_decoder.js"), str(folder)],
                           check=True)
        print(f"CSV column phase bytes: {len(before)} → {len(after)}", flush=True)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_REQUIRE_7Z") == "1", "benchmark CI profile")
    def test_hybrid_data_logger_has_real_7zip_reference(self):
        raw = fixture()
        stats = {}
        rows = {name: (size, ms) for name, size, ms in compare(raw, "data.csv", phase_profile=stats)}
        for name in ("7z LZMA2 · schnell", "7z LZMA2 · klein"):
            self.assertIsNotNone(rows[name][0])
        self.assertEqual(min(stats["sizes"].values()), rows["SimpleOffice PhasePack"][0])
        print("CSV hybrid benchmark:", len(raw), stats["sizes"], rows, flush=True)

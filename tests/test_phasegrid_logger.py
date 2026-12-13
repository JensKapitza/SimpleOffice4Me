"""End-to-end PhaseGrid logger fixtures from the native SimpleOffice exporter."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app.datalogger_collectors import collect_linux
from app.datalogger_reporting import csv_content
from tools.benchmark_simpleoffice_datalogger_archives import datalogger_fixture
from tools.phasegrid_codec import pack, unpack
from tools.phasegrid_logger import HOW


def jitter_fixture():
    rng = random.Random(222)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [dict(measured_at=(start + timedelta(milliseconds=7000*i + rng.randrange(19))).isoformat(),
                 source_name='Test, "jitter"', source_kind="sensor", quality="good",
                 value=round(rng.uniform(-7.3, 5.2), 4), error_code=None) for i in range(600)]
    return csv_content(dict(channel_id="room", name="Logger", unit="°C"), rows).encode()


def hourly_fixture(gaps=True):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [dict(measured_at=(start + timedelta(hours=i)).isoformat(),
                 source_name="NO2", source_kind="sensor", quality="good",
                 value=(170 + (i * 3) % 97) / 10, error_code=None)
            for i in range(600) if not gaps or i % 23 != 19]
    return csv_content(dict(channel_id="city", name="Station", unit="µg/m³"), rows).encode()


def precise_fixture():
    raw = hourly_fixture().decode().splitlines(keepends=True)
    words = ("-0.0000000", "-0", "1.00000000", "1E-07", "0.000", "")
    for i, line in enumerate(raw[1:], 1):
        cells = line.split(",")
        cells[6] = words[i % len(words)] if i % 23 < 6 else f"{12 + i % 4}.{i % 200:04d}01234"
        raw[i] = ",".join(cells)
    return "".join(raw).encode()


class PhaseGridLoggerTests(unittest.TestCase):
    def test_exact_precision_with_signed_zeros_exponents_and_empty_cells(self):
        raw = precise_fixture()
        archive, report = pack(raw)
        self.assertEqual("logger-exact", report["coding"])
        self.assertEqual(raw, unpack(archive))
        regular, _ = pack(hourly_fixture())
        self.assertEqual(b"PGC0", regular[41:45])

    def test_prefers_measured_cadence_with_missing_observations(self):
        for gaps in (True, False):
            with self.subTest(gaps=gaps):
                raw = hourly_fixture(gaps)
                archive, report = pack(raw)
                self.assertEqual("logger-grid", report["coding"])
                self.assertEqual(3_600_000_000, HOW.unpack_from(archive, 41)[4])
                self.assertEqual(raw, unpack(archive))

    def test_unrounded_native_memory_sample_keeps_its_spelling(self):
        with patch("app.datalogger_collectors.Path.read_text",
                   return_value="MemTotal: 3 kB\nMemAvailable: 2 kB\n"):
            value = collect_linux({"metric": "memory_used_percent"})
        row = dict(measured_at="2026-01-01T00:00:00+00:00", value=value,
                   source_name="Linux", source_kind="linux", quality="good", error_code=None)
        raw = csv_content(dict(channel_id="ram", name="RAM", unit="%"),
                          [dict(row, measured_at=(datetime(2026, 1, 1, tzinfo=timezone.utc) +
                                                   timedelta(minutes=i)).isoformat()) for i in range(120)]).encode()
        self.assertIn(str(value).encode(), raw)
        archive, report = pack(raw)
        self.assertEqual("logger-exact", report["coding"])
        self.assertEqual(b"PGC1", archive[41:45])
        self.assertEqual(raw, unpack(archive))
        atypical = raw.replace(str(value).encode(), b"not a number", 1)
        fallback, info = pack(atypical)
        self.assertNotIn(info["coding"], ("logger-grid", "logger-exact"))
        self.assertEqual(atypical, unpack(fallback))

    def test_native_export_lossless_and_does_not_normalize(self):
        for raw in (datalogger_fixture('Messstation A'),
                    datalogger_fixture('Mini-Station, "Innenraum"\r\nAnbau'), jitter_fixture()):
            with self.subTest(length=len(raw)):
                archive, report = pack(raw)
                self.assertEqual("logger-grid", report["coding"])
                self.assertLess(len(archive), len(raw) // 8)
                self.assertEqual(raw, unpack(archive))
                for bad in (archive + b"\0", archive[:-1], archive[:8] + bytes((archive[8] ^ 1,)) + archive[9:]):
                    with self.assertRaises(ValueError):
                        unpack(bad)
        atypical = datalogger_fixture("Station", 100).replace(b",sensor,", b',"sensor",', 1)
        archive, report = pack(atypical)
        self.assertNotEqual("logger-grid", report["coding"])
        self.assertEqual(atypical, unpack(archive))

    @unittest.skipUnless(shutil.which("node"), "requires Node for independent JS decoder")
    def test_exact_javascript_multiline_and_jitter(self):
        js = Path(__file__).resolve().parents[1] / "static/js"
        script = """const fs=require('node:fs'),path=require('node:path'),a=require('node:assert/strict');
const [js,w]=process.argv.slice(1);
require(path.join(js,'phasegrid_logger.js'));require(path.join(js,'phasegrid_decoder.js'));
const load=n=>new Uint8Array(fs.readFileSync(path.join(w,n)));
(async()=>{for(const n of [0,1,2,3]){
 const frame=load('frame'+n);a.deepEqual(await SimpleOfficePhaseGrid.unpack(frame),load('raw'+n));
 frame[41+32]^=1;await a.rejects(SimpleOfficePhaseGrid.unpack(frame));
}})().catch(e=>{console.error(e);process.exit(1);});"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            data = (datalogger_fixture('Mini-Station, "Innenraum"\r\nAnbau'), jitter_fixture(), hourly_fixture(), precise_fixture())
            for i, raw in enumerate(data):
                archive, _ = pack(raw)
                (folder / f"raw{i}").write_bytes(raw)
                (folder / f"frame{i}").write_bytes(archive)
            subprocess.run(["node", "-e", script, str(js), work], check=True)

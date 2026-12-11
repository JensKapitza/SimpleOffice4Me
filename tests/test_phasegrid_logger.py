"""End-to-end PhaseGrid logger fixtures from the native SimpleOffice exporter."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import unittest

from app.datalogger_reporting import csv_content
from tools.benchmark_simpleoffice_datalogger_archives import datalogger_fixture
from tools.phasegrid_codec import pack, unpack


def jitter_fixture():
    rng = random.Random(222)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = [dict(measured_at=(start + timedelta(milliseconds=7000*i + rng.randrange(19))).isoformat(),
                 source_name='Test, "jitter"', source_kind="sensor", quality="good",
                 value=round(rng.uniform(-7.3, 5.2), 4), error_code=None) for i in range(600)]
    return csv_content(dict(channel_id="room", name="Logger", unit="°C"), rows).encode()


class PhaseGridLoggerTests(unittest.TestCase):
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
(async()=>{for(const n of [0,1]){
 const frame=load('frame'+n);a.deepEqual(await SimpleOfficePhaseGrid.unpack(frame),load('raw'+n));
 frame[41+32]^=1;await a.rejects(SimpleOfficePhaseGrid.unpack(frame));
}})().catch(e=>{console.error(e);process.exit(1);});"""
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            data = (datalogger_fixture('Mini-Station, "Innenraum"\r\nAnbau'), jitter_fixture())
            for i, raw in enumerate(data):
                archive, _ = pack(raw)
                (folder / f"raw{i}").write_bytes(raw)
                (folder / f"frame{i}").write_bytes(archive)
            subprocess.run(["node", "-e", script, str(js), work], check=True)

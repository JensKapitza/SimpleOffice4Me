"""Exercise atomic publication through the real operator CLI."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == "posix", "SMART report deployment uses POSIX file guards")
class SmartReportPublicationTests(unittest.TestCase):
    def setUp(self):
        self.measured = int(time.time())

    @staticmethod
    def snapshot(measured):
        return json.dumps({"smartctl": {"exit_status": 8}, "local_time": {"time_t": measured}}).encode()

    def run_cli(self, *args, raw=None):
        if raw is None:
            raw = self.snapshot(self.measured)
        return subprocess.run([sys.executable, "-m", "tools.datalogger_smart_snapshot", *args],
                              input=raw, capture_output=True, check=False)

    def test_atomically_replaces_report_without_changing_open_reader(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "report.json"
            target.write_bytes(b'old report')
            with target.open("rb") as old_reader:
                result = self.run_cli("--health-report", "--output", str(target))
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(b"", result.stdout)
                self.assertEqual(b'old report', old_reader.read())
            self.assertEqual({"schema": 1, "checked_at": self.measured, "healthy": 0}, json.loads(target.read_bytes()))
            self.assertEqual(0o600, stat.S_IMODE(target.stat().st_mode))
            self.assertEqual([target], list(Path(work).iterdir()))

    def test_invalid_input_preserves_previous_report(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "report.json"
            target.write_bytes(b'previous report')
            result = self.run_cli("--health-report", "--output", str(target), raw=b'{invalid')
            self.assertEqual(1, result.returncode)
            self.assertEqual(b'previous report', target.read_bytes())
            self.assertEqual(b"", result.stdout)
            self.assertEqual([target], list(Path(work).iterdir()))

    def test_unusable_measurement_does_not_replace_report(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "report.json"
            previous = json.dumps({"schema": 1, "checked_at": self.measured, "healthy": 1}).encode()
            target.write_bytes(previous)
            for measured in (self.measured - 180, self.measured + 600):
                with self.subTest(measured=measured):
                    result = self.run_cli("--health-report", "--output", str(target), raw=self.snapshot(measured))
                    self.assertEqual(1, result.returncode)
                    self.assertEqual(b"", result.stdout)
                    self.assertIn(b"SMART", result.stderr)
                    self.assertEqual(previous, target.read_bytes())
                    self.assertEqual([target], list(Path(work).iterdir()))
                    # Offline conversion still preserves historical measurement times.
                    offline = self.run_cli("--health-report", raw=self.snapshot(measured))
                    self.assertEqual(0, offline.returncode)
                    self.assertEqual(measured, json.loads(offline.stdout)["checked_at"])

    def test_failed_replace_leaves_no_temporary_report(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "report.json"
            target.mkdir()
            result = self.run_cli("--health-report", "--output", str(target))
            self.assertEqual(1, result.returncode)
            self.assertEqual(b"", result.stdout)
            self.assertTrue(target.is_dir())
            self.assertEqual([target], list(Path(work).iterdir()))

    def test_output_is_explicit_health_report_only_and_absolute(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "report.json"
            result = self.run_cli("--output", str(target))
            self.assertNotEqual(0, result.returncode)
            self.assertFalse(target.exists())
            result = self.run_cli("--health-report", "--output", "relative-report.json")
            self.assertNotEqual(0, result.returncode)
            self.assertFalse(Path("relative-report.json").exists())
            result = self.run_cli("--health-report")
            self.assertEqual(0, result.returncode)
            self.assertEqual({"schema": 1, "checked_at": self.measured, "healthy": 0}, json.loads(result.stdout))

import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import suppress
from pathlib import Path
from unittest.mock import patch

from app.local_system_status import local_capability_catalog
from tools import datalogger_smart_snapshot as smart_snapshot


class SmartReportProducerTests(unittest.TestCase):
    def test_only_actual_health_and_measurement_time_are_published(self):
        data = {"smartctl": {"exit_status": 0}, "smart_status": {"passed": True},
                "local_time": {"time_t": 100}, "serial_number": "private"}
        self.assertEqual({"schema": 1, "checked_at": 100, "healthy": 1}, smart_snapshot.health_report(data))
        data["smartctl"]["exit_status"] = 8
        self.assertEqual(0, smart_snapshot.health_report(data)["healthy"])
        for timestamp in (None, True, 0, 100.0):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                smart_snapshot.health_report({**data, "local_time": {"time_t": timestamp}})
        with self.assertRaises(ValueError):
            smart_snapshot.health_report({"smartctl": {"exit_status": 0}, "local_time": {"time_t": 100},
                           "temperature": {"current": 35}})


    def test_cli_report_keeps_measurement_time_and_rejects_duplicate_fields(self):
        raw = b'{"smartctl":{"exit_status":8},"local_time":{"time_t":123},"serial_number":"private"}'
        cmd = [sys.executable, "-m", "tools.datalogger_smart_snapshot", "--health-report"]
        result = subprocess.run(cmd, input=raw, capture_output=True, check=False)
        self.assertEqual(0, result.returncode)
        self.assertEqual({"schema": 1, "checked_at": 123, "healthy": 0}, json.loads(result.stdout))
        duplicate = raw.replace(b'"exit_status":8', b'"exit_status":8,"exit_status":0')
        result = subprocess.run(cmd, input=duplicate, capture_output=True, check=False)
        self.assertEqual(1, result.returncode)
        self.assertEqual(b"", result.stdout)
        self.assertNotIn(b"private", result.stderr)


@unittest.skipUnless(os.name == "posix", "Deployment report uses POSIX file guards")
class RemoteSmartStatusTests(unittest.TestCase):
    def catalog(self, allowed):
        return local_capability_catalog("unused", documents_allowed=False,
                                        document_browser_url="/documents/", smart_allowed=allowed)["smart"]

    def test_fresh_health_only_and_no_probe_without_permission(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "report.json"
            with patch.dict(os.environ, {"SIMPLEOFFICE_SMART_STATUS_FILE": str(path)}), patch(
                    "app.local_system_status.time.time", return_value=200):
                for health in (0, 1):
                    path.write_text(json.dumps({"schema": 1, "checked_at": 100, "healthy": health}))
                    self.assertEqual({"kind": "status", "status": "available",
                                      "value": {"healthy": health, "checked_at": 100}}, self.catalog(True))
                with patch("app.local_system_status.os.open", side_effect=AssertionError("denied read")):
                    self.assertEqual({"kind": "status", "status": "unavailable"}, self.catalog(False))

    def test_rejects_stale_future_ambiguous_malformed_and_nonregular_reports(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "report.json"
            unavailable = {"kind": "status", "status": "unavailable"}
            with patch.dict(os.environ, {"SIMPLEOFFICE_SMART_STATUS_FILE": str(path)}), patch(
                    "app.local_system_status.time.time", return_value=220):
                for raw in ('{"schema":1,"checked_at":100,"healthy":1}',
                            '{"schema":1,"checked_at":221,"healthy":1}',
                            '{"schema":true,"checked_at":200,"healthy":1}',
                            '{"schema":1,"checked_at":200,"healthy":true}',
                            '{"schema":1,"checked_at":200,"healthy":0,"healthy":1}',
                            '{"schema":1,"checked_at":200,"healthy":1,"device":"private"}',
                            '[' * 1200, 'x' * 4097):
                    with self.subTest(raw=raw[:90]):
                        path.write_text(raw)
                        self.assertEqual(unavailable, self.catalog(True))
                path.unlink()
                self.assertEqual(unavailable, self.catalog(True))
                target = Path(work) / "valid.json"
                target.write_text('{"schema":1,"checked_at":200,"healthy":1}')
                path.symlink_to(target)
                self.assertEqual(unavailable, self.catalog(True))
                path.unlink()
                os.mkfifo(path)
                self.assertEqual(unavailable, self.catalog(True))
                self.assertEqual('{"schema":1,"checked_at":200,"healthy":1}', target.read_text())

    def test_descriptor_closed_for_directory_and_stream_setup_error(self):
        with tempfile.TemporaryDirectory() as work:
            regular = Path(work) / "report.json"
            regular.write_text('{"schema":1,"checked_at":100,"healthy":1}')
            unavailable = {"kind": "status", "status": "unavailable"}
            for path, fail_stream in ((Path(work), False), (regular, True)):
                with self.subTest(path=path.name, fail_stream=fail_stream):
                    descriptor = os.open(path, os.O_RDONLY)
                    try:
                        with patch.dict(os.environ, {"SIMPLEOFFICE_SMART_STATUS_FILE": str(path)}), patch(
                                "app.local_system_status.os.open", return_value=descriptor):
                            if fail_stream:
                                with patch("app.local_system_status.os.fdopen", side_effect=OSError("setup failed")):
                                    self.assertEqual(unavailable, self.catalog(True))
                            else:
                                self.assertEqual(unavailable, self.catalog(True))
                        with self.assertRaises(OSError):
                            os.fstat(descriptor)
                    finally:
                        # Reclaim the leaked descriptor when running against the old implementation.
                        with suppress(OSError):
                            os.close(descriptor)

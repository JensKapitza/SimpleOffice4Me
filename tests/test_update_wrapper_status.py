"""Cross-platform wrapper contract with stub programs, no actual services or archives."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"


class UpdateWrapperStatusTests(unittest.TestCase):
    def run_wrapper(self, *, status, stop=0, update=0, start=0, after_stop=3):
        with tempfile.TemporaryDirectory(prefix="so-wrapper-fixture-") as temp:
            root = Path(temp)
            name = "update.bat" if WINDOWS else "update.sh"
            shutil.copy2(REPO / name, root / name)
            tools = root / "tools"
            tools.mkdir()
            for script, action, field in (
                ("service_control.py", "status", "MOCK_STATUS"),
                ("release_updater.py", "update", "MOCK_UPDATE"),
            ):
                (tools / script).write_text(
                    "import os, sys\n"
                    "from pathlib import Path\n"
                    "with (Path(__file__).resolve().parents[1]/'trace').open('a') as f:\n"
                    f"    f.write('{action}\\n')\n"
                    f"field='{field}'\n"
                    "if field=='MOCK_STATUS' and 'stop' in (Path(__file__).resolve().parents[1]/'trace').read_text().splitlines(): field='MOCK_AFTER_STOP'\n"
                    "sys.exit(int(os.environ[field]))\n",
                    encoding="utf-8",
                )
            for action, field in (("stop", "MOCK_STOP"), ("start", "MOCK_START")):
                script = root / (action + (".bat" if WINDOWS else ".sh"))
                if WINDOWS:
                    script.write_text(f"@echo off\necho {action}>>trace\nexit /b %{field}%\n", encoding="ascii")
                else:
                    script.write_text(f'#!/bin/sh\necho {action} >> trace\nexit "${field}"\n', encoding="ascii")
                    script.chmod(0o700)
            env = os.environ | {
                "PYTHON": sys.executable,
                "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
                "MOCK_STATUS": str(status), "MOCK_STOP": str(stop),
                "MOCK_UPDATE": str(update), "MOCK_START": str(start), "MOCK_AFTER_STOP": str(after_stop),
            }
            command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", name] if WINDOWS else ["bash", name]
            result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=30)
            trace = (root / "trace").read_text(encoding="ascii").splitlines()
            return result, trace

    def test_running_stops_updates_and_restarts(self):
        result, trace = self.run_wrapper(status=0)
        self.assertEqual(0, result.returncode)
        self.assertEqual(["status", "stop", "status", "update", "start"], trace)

    def test_confirmed_stopped_updates_without_restart(self):
        result, trace = self.run_wrapper(status=3)
        self.assertEqual(0, result.returncode)
        self.assertEqual(["status", "update"], trace)

    def test_unknown_status_aborts_before_change(self):
        for status in (1, 2, 127):
            with self.subTest(status=status):
                result, trace = self.run_wrapper(status=status)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual(["status"], trace)
                self.assertIn(b"Status", result.stderr)

    def test_failed_stop_prevents_update(self):
        result, trace = self.run_wrapper(status=0, stop=7)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(["status", "stop"], trace)

    def test_successful_stop_requires_confirmed_stillness(self):
        for status in (0, 1, 127):
            with self.subTest(status=status):
                result, trace = self.run_wrapper(status=0, after_stop=status)
                self.assertNotEqual(0, result.returncode)
                self.assertEqual(["status", "stop", "status"], trace)

    def test_failed_update_does_not_restart(self):
        result, trace = self.run_wrapper(status=0, update=7)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(["status", "stop", "status", "update"], trace)

    def test_failed_start_reports_failure(self):
        result, trace = self.run_wrapper(status=0, start=7)
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(["status", "stop", "status", "update", "start"], trace)


if __name__ == "__main__":
    unittest.main()

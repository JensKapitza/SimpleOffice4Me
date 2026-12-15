"""Run the real Piper acceptance result gate against disposable adb output."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


_RUNNER = Path(__file__).resolve().parents[1] / "tools/run_android_piper_acceptance.sh"
_MARKER = "INSTRUMENTATION_RESULT: stream=PIPER_NATIVE_OFFLINE_ACCEPTANCE_OK"


@unittest.skipUnless(os.name == "posix" and shutil.which("bash") and shutil.which("timeout"),
                     "POSIX command fixtures required")
class AndroidPiperAcceptanceRunnerTests(unittest.TestCase):
    def _gate(self, lines, status=0):
        script = _RUNNER.read_text(encoding="utf-8")
        footer = script[script.index("# -r is required:"):]
        with tempfile.TemporaryDirectory() as name:
            stub = Path(name) / "adb"
            stub.write_text(
                '#!/bin/sh\n'
                'test "$*" = "-s fixture shell am instrument -w -r fixture/Runner" || exit 52\n'
                'printf "%s" "$ADB_OUTPUT"\n'
                'exit "$ADB_STATUS"\n',
                encoding="utf-8",
            )
            stub.chmod(0o700)
            return subprocess.run(
                ["bash", "-c", 'set -euo pipefail\n'
                 'adb="$ANDROID_USER_HOME/adb"\nserial=fixture\ncomponent=fixture/Runner\n' + footer],
                env={**os.environ, "ANDROID_USER_HOME": name, "ADB_OUTPUT": lines, "ADB_STATUS": str(status)},
                capture_output=True, text=True, timeout=5, check=False,
            )

    def test_exact_raw_marker_and_single_final_success_code_pass(self):
        result = self._gate(f"{_MARKER}\r\nINSTRUMENTATION_CODE: -1\r\n")
        self.assertEqual(0, result.returncode, result.stderr)

    def test_only_marker_or_false_success_code_do_not_pass(self):
        for suffix in ("", "INSTRUMENTATION_CODE: 0\n", "INSTRUMENTATION_CODE: -1\nINSTRUMENTATION_CODE: 0\n"):
            with self.subTest(suffix=suffix):
                result = self._gate(f"{_MARKER}\n{suffix}")
                self.assertNotEqual(0, result.returncode)
                self.assertIn("single success code", result.stderr)

    def test_payload_and_transport_failure_are_both_rejected(self):
        self.assertNotEqual(0, self._gate("INSTRUMENTATION_CODE: -1\n").returncode)
        self.assertNotEqual(0, self._gate(f"{_MARKER}\nINSTRUMENTATION_CODE: -1\n", status=2).returncode)

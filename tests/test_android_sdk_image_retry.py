"""Verify the bounded SDK retry without downloading or starting an emulator."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/run_android_nfc_fallback_acceptance.sh"
ARCHIVE_ERROR = ("Warning: An error occurred while preparing SDK package Google APIs Intel "
                 "x86_64 Atom System Image: Error on ZipFile unknown archive.")


class AndroidSdkImageRetryTests(unittest.TestCase):
    def run_install(self, message, first_exit, second_exit=0):
        content = SCRIPT.read_text(encoding="utf-8")
        start = content.index("  # Retry only the known unreadable SDK")
        end = content.index("  timeout 30 adb start-server", start)
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            manager = root / "cmdline-tools/latest/bin/sdkmanager"
            manager.parent.mkdir(parents=True)
            manager.write_text(
                '#!/bin/sh\n'
                'printf "%s\\n" "$*" >> "$RUNNER_TEMP/calls"\n'
                'case "$(wc -l < "$RUNNER_TEMP/calls")" in\n'
                '  1) printf "%s\\n" "$FIRST_MESSAGE" >&2; exit "$FIRST_EXIT";;\n'
                '  *) exit "$SECOND_EXIT";;\n'
                'esac\n',
                encoding="utf-8",
            )
            manager.chmod(0o700)
            result = subprocess.run(
                ["bash", "-c", 'set -euo pipefail\nsdk="$RUNNER_TEMP"\n'
                 'image="system-images;android-35;google_apis;x86_64"\n' + content[start:end]],
                env={**os.environ, "RUNNER_TEMP": name, "FIRST_MESSAGE": message,
                     "FIRST_EXIT": str(first_exit), "SECOND_EXIT": str(second_exit)},
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual([], list(root.glob("sdk-install.*")))
            calls = (root / "calls").read_text(encoding="utf-8").splitlines()
            self.assertTrue(all(line == "platform-tools emulator system-images;android-35;google_apis;x86_64"
                                for line in calls))
            return result, len(calls)

    def test_success_and_unrelated_failure_do_not_retry(self):
        for message, code in (("ready", 0), ("License check failed", 9)):
            with self.subTest(message=message):
                result, calls = self.run_install(message, code)
                self.assertEqual((code, 1), (result.returncode, calls))

    def test_known_archive_failure_retries_once_and_preserves_a_second_failure(self):
        for retry_code in (0, 7):
            with self.subTest(retry_code=retry_code):
                result, calls = self.run_install(ARCHIVE_ERROR, 1, retry_code)
                self.assertEqual((retry_code, 2), (result.returncode, calls))
                self.assertIn("Retrying the same Android SDK", result.stderr)

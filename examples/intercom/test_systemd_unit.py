from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest


class SystemdUnitTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd verifier unavailable")
    def test_floor_unit_is_valid_without_enabling_or_starting_it(self):
        unit = Path(__file__).with_name("simpleoffice-intercom-floor.service")
        with tempfile.TemporaryDirectory() as runtime:
            result = subprocess.run(
                ["systemd-analyze", "--user", "verify", str(unit)],
                env={**os.environ, "XDG_RUNTIME_DIR": runtime},
                capture_output=True, text=True, timeout=10,
            )
        self.assertEqual(0, result.returncode, result.stderr)

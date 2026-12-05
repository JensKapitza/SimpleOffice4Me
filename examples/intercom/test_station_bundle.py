from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from build_station_bundle import build, PREFIX, RUNTIME


class StationBundleTest(unittest.TestCase):
    def test_exact_runtime_bundle_is_reproducible_and_launches_without_repo(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            first, second = root / "first.zip", root / "second.zip"
            self.assertEqual(build(first), build(second))
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with self.assertRaises(FileExistsError):
                build(first)
            with ZipFile(first) as bundle:
                self.assertEqual({"LICENSE", *(PREFIX + name for name in RUNTIME)}, set(bundle.namelist()))
                self.assertIsNone(bundle.testzip())
                bundle.extractall(root / "extract")  # Verified allowlist from this build.
            launched = root / "extract" / PREFIX
            for command in ("run_station.py", "send_door_ring.py", "import_camera_plan.py", "csi_snapshot.py"):
                with self.subTest(command=command):
                    result = subprocess.run(
                        [sys.executable, "-E", str(launched / command), "--help"],
                        cwd=root, capture_output=True, text=True, timeout=5,
                    )
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertIn("usage:", result.stdout)
            # This subprocess proves unpacked itself can exercise the real pair.
            report = subprocess.run(
                [sys.executable, "-E", str(launched / "test_run_station.py"), "-v"],
                cwd=root, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(0, report.returncode, report.stderr)
            self.assertIn("test_real_sender_keeps_pending_until_paired_floor_is_back", report.stderr)

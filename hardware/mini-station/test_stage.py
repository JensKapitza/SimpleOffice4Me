from pathlib import Path
import hashlib
import json
import stat
import subprocess
import sys
import tempfile
import unittest

from stage_overlay import stage


SOURCE = Path(__file__).resolve().parent


class StagingTests(unittest.TestCase):
    def test_staged_agent_runs_and_keeps_unpaired_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "new-overlay"
            stage(SOURCE, output)
            payload = json.loads((output / "simpleoffice-scanstation.manifest.json").read_text())
            self.assertEqual(2, len(payload["files_sha256"]))
            for name, digest in payload["files_sha256"].items():
                self.assertEqual(digest, hashlib.sha256((output / name).read_bytes()).hexdigest())
            unit = output / "etc/systemd/system/multi-user.target.wants/simpleoffice-scanstation-health.service"
            self.assertTrue(unit.is_symlink())
            fixture = root / "model"
            fixture.write_bytes(b"Raspberry Pi Zero 2 W Rev 1.0\x00")
            status = root / "status.json"
            subprocess.run([sys.executable, "-I", str(output / "usr/lib/simpleoffice-scanstation/station_health.py"),
                            "--model-path", str(fixture), "--status", str(status)], check=True)
            status_content = json.loads(status.read_text())
            self.assertEqual("Raspberry Pi Zero 2 W", status_content["hardware"])
            self.assertEqual("unpaired", status_content["state"])
            self.assertEqual("not_requested", status_content["network_join"])
            self.assertEqual(0o600, stat.S_IMODE(status.stat().st_mode))

    def test_existing_output_and_incomplete_payload_are_non_destructive(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output = root / "existing"
            output.mkdir()
            precious = output / "keep.txt"
            precious.write_text("keep")
            with self.assertRaises(ValueError):
                stage(SOURCE, output)
            self.assertEqual("keep", precious.read_text())
            with self.assertRaises(FileNotFoundError):
                stage(root, root / "new")
            self.assertFalse((root / "new").exists())

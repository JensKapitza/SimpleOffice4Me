"""Fixed Linux worker diagnostics: file freshness, not authorization."""
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simpleoffice_linux_worker_profiles import LINUX_REMOTE_PRESETS
from simpleoffice_linux_worker_readiness import (
    configured_worker_readiness, fixed_profile_readiness, publish_worker_readiness,
)


@unittest.skipUnless(os.name == "posix", "Linux worker POSIX fixture")
class LinuxWorkerReadinessTest(unittest.TestCase):
    def test_fixed_probes_never_run_a_program_or_echo_unknown_profiles(self):
        programs = {"Xvfb", "ffmpeg", "soffice"}
        probed = []

        def executable(name):
            probed.append(name)
            return name in programs

        result = fixed_profile_readiness({"libreoffice", "nautilus", "gimp", "unknown"},
                                         supported=True, is_executable=executable)
        self.assertEqual({
            "libreoffice": "prerequisites_present",
            "nautilus": "missing_private_session_bus",
            "gimp": "missing_program",
        }, result)
        self.assertNotIn("unknown", probed)
        self.assertEqual(1, probed.count("ffmpeg"))

    def test_report_updates_atomically_and_does_not_inflate_readiness(self):
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "worker.json"
            with patch.dict(os.environ, {"SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE": str(target)}):
                publish_worker_readiness(target, now=100)
                current = json.loads(target.read_bytes())
                self.assertEqual(set(LINUX_REMOTE_PRESETS), set(current["profiles"]))
                self.assertEqual(0o640, stat.S_IMODE(target.stat().st_mode))
                original_inode = target.stat().st_ino
                self.assertEqual({"libreoffice": current["profiles"]["libreoffice"]},
                                 configured_worker_readiness({"libreoffice"}, now=101))
                publish_worker_readiness(target, now=102)
                self.assertNotEqual(original_inode, target.stat().st_ino)
                unavailable = {"libreoffice": "unavailable"}
                self.assertEqual(unavailable, configured_worker_readiness({"libreoffice"}, now=122))
                target.write_text(
                    '{"schema":1,"schema":1,"checked_at":102,"profiles":{"libreoffice":"prerequisites_present"}}'
                )
                self.assertEqual(unavailable, configured_worker_readiness({"libreoffice"}, now=102))
                target.unlink()
                os.mkfifo(target)
                self.assertEqual(unavailable, configured_worker_readiness({"libreoffice"}, now=102))

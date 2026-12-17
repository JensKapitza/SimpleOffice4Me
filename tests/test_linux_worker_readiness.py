"""Fixed Linux worker diagnostics: file freshness, not authorization."""
import errno
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from simpleoffice_linux_worker_profiles import LINUX_REMOTE_PRESETS
from simpleoffice_linux_worker_readiness import (
    configured_worker_diagnosis, configured_worker_readiness, fixed_profile_readiness, publish_worker_readiness,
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

    def test_invalid_report_closes_descriptor_on_every_failure(self):
        real_open = os.open
        with tempfile.TemporaryDirectory() as work:
            regular = Path(work) / "worker.json"
            regular.write_text("{}")
            for path, fail_stream in ((Path(work), False), (regular, True)):
                with self.subTest(path=path.name, fail_stream=fail_stream):
                    descriptors = []

                    def record_open(*args, **kwargs):
                        descriptor = real_open(*args, **kwargs)
                        descriptors.append(descriptor)
                        return descriptor

                    try:
                        with patch.dict(os.environ, {"SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE": str(path)}), patch(
                            "simpleoffice_linux_worker_readiness.os.open", side_effect=record_open,
                        ), patch("simpleoffice_linux_worker_readiness.os.fdopen", wraps=os.fdopen) as fdopen:
                            if fail_stream:
                                fdopen.side_effect = OSError("synthetic stream construction failure")
                            self.assertEqual({"gedit": "unavailable"}, configured_worker_readiness({"gedit"}, now=100))
                        self.assertEqual(1, len(descriptors))
                        with self.assertRaises(OSError) as closed:
                            os.fstat(descriptors[0])
                        self.assertEqual(errno.EBADF, closed.exception.errno)
                    finally:
                        # Keep a red regression run from leaking the test descriptor.
                        for descriptor in descriptors:
                            try:
                                os.close(descriptor)
                            except OSError as exc:
                                if exc.errno != errno.EBADF:
                                    raise

    def test_diagnosis_distinguishes_report_lifecycle_without_changing_readiness(self):
        enabled = {"gedit"}
        unknown = {"gedit": "unavailable"}
        setting = "SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE"
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "worker.json"
            with patch.dict(os.environ, {setting: ""}):
                self.assertEqual(("unconfigured", unknown), configured_worker_diagnosis(enabled, now=100))
            with patch.dict(os.environ, {setting: str(target)}):
                self.assertEqual(("missing", unknown), configured_worker_diagnosis(enabled, now=100))
                target.write_text(json.dumps({"schema": 1, "checked_at": 100,
                                              "profiles": {"gedit": "missing_program"}}), encoding="utf-8")
                self.assertEqual(("current", {"gedit": "missing_program"}),
                                 configured_worker_diagnosis(enabled, now=101))
                self.assertEqual(("expired", unknown), configured_worker_diagnosis(enabled, now=130))
                self.assertEqual(("invalid", unknown), configured_worker_diagnosis(enabled, now=99))
                target.write_text("invalid", encoding="utf-8")
                self.assertEqual(("invalid", unknown), configured_worker_diagnosis(enabled, now=101))

    def test_diagnosis_samples_time_after_opening_report(self):
        enabled = {"gedit"}
        known = {"gedit": "missing_program"}
        unknown = {"gedit": "unavailable"}
        real_open = os.open
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "worker.json"
            replacement = Path(work) / "next.json"
            for checked_at, start, after_open, expected in (
                (101, 100, 101, ("current", known)),
                (100, 119, 120, ("expired", unknown)),
                (102, 100, 101, ("invalid", unknown)),
            ):
                with self.subTest(checked_at=checked_at, after_open=after_open):
                    target.write_text("{}", encoding="utf-8")
                    replacement.write_text(json.dumps({"schema": 1, "checked_at": checked_at,
                                                       "profiles": known}), encoding="utf-8")
                    clock = start

                    def open_after_publication(*args, **kwargs):
                        nonlocal clock
                        replacement.replace(target)
                        clock = after_open
                        return real_open(*args, **kwargs)

                    with patch.dict(os.environ, {"SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE": str(target)}), patch(
                        "simpleoffice_linux_worker_readiness.os.open", side_effect=open_after_publication,
                    ), patch("simpleoffice_linux_worker_readiness.time.time", side_effect=lambda: clock):
                        self.assertEqual(expected, configured_worker_diagnosis(enabled))

    def test_metadata_failure_closes_descriptor_without_opening_stream(self):
        real_open = os.open
        descriptors = []

        def record_open(*args, **kwargs):
            descriptor = real_open(*args, **kwargs)
            descriptors.append(descriptor)
            return descriptor

        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "worker.json"
            target.write_text("{}")
            try:
                with patch.dict(os.environ, {"SIMPLEOFFICE_LINUX_WORKER_STATUS_FILE": str(target)}), patch(
                    "simpleoffice_linux_worker_readiness.os.open", side_effect=record_open,
                ), patch("simpleoffice_linux_worker_readiness.os.fstat", side_effect=OSError(errno.EIO, "metadata")), patch(
                    "simpleoffice_linux_worker_readiness.os.fdopen", wraps=os.fdopen,
                ) as fdopen:
                    self.assertEqual({"gedit": "unavailable"}, configured_worker_readiness({"gedit"}, now=100))
                    fdopen.assert_not_called()
                self.assertEqual(1, len(descriptors))
                with self.assertRaises(OSError) as closed:
                    os.fstat(descriptors[0])
                self.assertEqual(errno.EBADF, closed.exception.errno)
            finally:
                for descriptor in descriptors:
                    try:
                        os.close(descriptor)
                    except OSError as exc:
                        if exc.errno != errno.EBADF:
                            raise

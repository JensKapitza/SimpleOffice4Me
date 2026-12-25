"""Frozen desktop seed and one-time provisioning contracts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import desktop_piper_python as seed, optional_local_setup as optional


class DesktopPiperPythonTests(unittest.TestCase):
    def test_seed_integrity_and_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = root / "bundle"
            (bundle / "bin").mkdir(parents=True)
            interpreter = bundle / "bin/python"
            interpreter.write_bytes(b"synthetic executable")
            interpreter.chmod(0o700)
            metadata = {"schema": 1, "version": "3.14", "python_version": "3.14.0",
                        "files": {"bin/python": hashlib.sha256(interpreter.read_bytes()).hexdigest()}}
            (bundle / seed.MANIFEST).write_text(json.dumps(metadata), encoding="utf-8")
            components = root / "components"
            components.mkdir()
            stage = components / ".stage"
            stage.mkdir()
            target = seed.persist_seed(bundle, components, stage, expected_version="3.14")
            self.assertEqual(target, seed.persist_seed(bundle, components, stage, expected_version="3.14"))
            (target / "bin/python").write_bytes(b"modified")
            with self.assertRaises(ValueError):
                seed.persist_seed(bundle, components, stage, expected_version="3.14")
            self.assertEqual((target / "bin/python").read_bytes(), b"modified")
            with self.assertRaises(ValueError):
                seed.verified_seed(bundle, expected_version="3.12")

    def test_frozen_child_environment_does_not_inherit_bootloader_paths(self):
        with patch.dict(os.environ, {"PYTHONHOME": "untrusted", "PYTHONPATH": "untrusted",
                                    "LD_LIBRARY_PATH": "untrusted", "PIP_INDEX_URL": "untrusted"}):
            env = seed.child_environment(Path("/fixture/base"))
        self.assertEqual(env["LD_LIBRARY_PATH"], str(Path("/fixture/base") / "lib"))
        self.assertEqual(env["ORT_DISABLE_TELEMETRY"], "1")
        self.assertEqual(env["PIP_CONFIG_FILE"], os.devnull)
        for key in ("PYTHONHOME", "PYTHONPATH", "PIP_INDEX_URL"):
            self.assertNotIn(key, env)

    def test_first_start_only_for_real_bundled_appimage(self):
        with patch.object(seed, "bundle_path", return_value=Path("/fixture")), patch.dict(os.environ, {}, clear=True):
            self.assertFalse(seed.first_start_enabled())
            with patch.dict(os.environ, {"APPIMAGE": "/fixture.AppImage"}):
                self.assertTrue(seed.first_start_enabled())
        with patch.object(seed, "bundle_path", return_value=None), patch.dict(os.environ, {"APPIMAGE": "/fixture.AppImage"}):
            self.assertFalse(seed.first_start_enabled())

    def test_first_start_is_one_attempt_and_does_not_retry_failure_or_cancel(self):
        for state in ("failed", "cancelled"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(seed, "first_start_enabled", return_value=True), \
                     patch.object(seed, "bundle_path", return_value=Path("/fixture")), \
                     patch.object(optional.optional_piper_runtime, "install_supported", return_value=True), \
                     patch.object(optional, "resolve_command", return_value=None), \
                     patch.object(optional._ADMISSION, "acquire", return_value=True), \
                     patch.object(optional._WORKERS, "submit") as submit:
                    self.assertEqual("queued", optional.queue(root, optional.PIPER_ENGINE, desktop_first_start=True))
                    self.assertEqual("queued", optional.queue(root, optional.PIPER_ENGINE, desktop_first_start=True))
                    payload = optional._read(root)
                    payload[optional.PIPER_ENGINE]["state"] = state
                    optional.atomic_json_write(optional._job_file(root), payload)
                    self.assertEqual(state, optional.queue(root, optional.PIPER_ENGINE, desktop_first_start=True))
                    submit.assert_called_once()
                    self.assertEqual(set(payload), {"_desktop_piper_first_start", optional.PIPER_ENGINE})

    def test_appimage_same_name_host_tool_never_shadows_managed_speech(self):
        from app import component_runtime, optional_piper_runtime as runtime
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            host = root / "host-piper"
            host.write_text("unrelated fixture program", encoding="utf-8")
            host.chmod(0o700)
            with patch.object(seed, "first_start_enabled", return_value=True), \
                 patch.object(component_runtime.shutil, "which", return_value=str(host)) as which, \
                 patch.object(runtime, "install_supported", return_value=True):
                self.assertIsNone(component_runtime.resolve_command("piper", root))
                components = root / runtime.CONTROL_DIR / "components"
                target = components / f"piper-{runtime.VERSION}-{runtime._runtime_tag()}-linux-x86_64"
                bindir = target / "bin"
                bindir.mkdir(parents=True)
                for name in ("python", "piper"):
                    executable = bindir / name
                    executable.write_text("synthetic verified runtime fixture", encoding="utf-8")
                    executable.chmod(0o700)
                wrapper = components / "bin" / "piper"
                runtime._write_manifest(components, wrapper, target)
                self.assertEqual(str(wrapper), component_runtime.resolve_command("piper", root))
                which.assert_not_called()
            with patch.object(seed, "first_start_enabled", return_value=False), \
                 patch.object(component_runtime.shutil, "which", return_value=str(host)):
                self.assertEqual(str(host), component_runtime.resolve_command("piper", root))
            self.assertEqual(host.read_text(), "unrelated fixture program")

    def test_appimage_first_start_queues_even_with_same_name_host_tool(self):
        from app import component_runtime, optional_piper_runtime as runtime
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(seed, "first_start_enabled", return_value=True), \
                 patch.object(seed, "bundle_path", return_value=Path("/fixture")), \
                 patch.object(runtime, "install_supported", return_value=True), \
                 patch.object(component_runtime.shutil, "which", return_value="/usr/bin/piper"), \
                 patch.object(optional._ADMISSION, "acquire", return_value=True), \
                 patch.object(optional._WORKERS, "submit") as submit:
                self.assertEqual("queued", optional.queue(root, optional.PIPER_ENGINE, desktop_first_start=True))
                submit.assert_called_once()

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_TEST_REAL_PIPER_SEED") == "1",
                         "explicit real CPython seed test")
    def test_real_seed_venv_survives_mount_and_stage_relocation(self):
        expected = f"{sys.version_info.major}.{sys.version_info.minor}"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            components = root / "components"
            components.mkdir()
            bundle = seed.build_seed(root / "mount")
            stage = components / ".stage"
            stage.mkdir()
            base = seed.persist_seed(bundle, components, stage, expected_version=expected)
            venv = stage / "runtime"
            env = seed.child_environment(base)
            subprocess.run([str(base / "bin/python"), "-m", "venv", str(venv)],
                           env=env, check=True, timeout=90)
            seed.prepare_venv_launcher(venv, base)
            runtime = components / "piper"
            venv.rename(runtime)
            shutil.rmtree(bundle)
            hostile = dict(os.environ, PYTHONHOME="/invalid-frozen-prefix",
                           PYTHONPATH="/invalid-frozen-path", LD_LIBRARY_PATH="/invalid-frozen-libs")
            output = subprocess.check_output([str(runtime / "bin/python"), "-c",
                "import sys, ssl, sqlite3; print(sys.prefix); print(sys.base_prefix)"],
                env=hostile, text=True, timeout=30).splitlines()
            self.assertEqual(output, [str(runtime), str(base)])
            subprocess.run([str(runtime / "bin/python"), "-m", "pip", "check"],
                           env=hostile, check=True, timeout=30)
            seed.verified_seed(base, expected_version=expected)

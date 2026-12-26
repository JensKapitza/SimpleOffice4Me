from __future__ import annotations

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from app import optional_piper_runtime as runtime
from app.component_runtime import resolve_command


class _Response(BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()
        return False


class PiperRuntimeManifestTests(unittest.TestCase):
    def test_incomplete_managed_launcher_is_not_advertised(self):
        with tempfile.TemporaryDirectory() as directory:
            components = Path(directory)
            target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            bindir = target / "bin"
            bindir.mkdir(parents=True)
            for name in ("python", "piper"):
                path = bindir / name
                path.write_bytes(b"fixture")
                path.chmod(0o700)
            wrapper = components / "piper"
            wrapper.write_bytes(runtime._launcher_content(target))
            wrapper.chmod(0o700)
            marker = target / runtime._INCOMPLETE_MARKER
            with patch.object(runtime, "install_supported", return_value=True), \
                    patch.object(runtime, "_runtime_tag", return_value="cp314"):
                self.assertTrue(runtime.managed_launcher_usable(wrapper, components))
                for content in (runtime.VERSION, "invalid"):
                    with self.subTest(content=content):
                        marker.write_text(content, encoding="ascii")
                        self.assertFalse(runtime.managed_launcher_usable(wrapper, components))
                        self.assertEqual(content, marker.read_text(encoding="ascii"))
                marker.unlink()
                self.assertTrue(runtime.managed_launcher_usable(wrapper, components))

    def test_recovery_may_validate_marked_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            components = Path(directory)
            target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            bindir = target / "bin"
            bindir.mkdir(parents=True)
            for name in ("python", "piper"):
                path = bindir / name
                path.write_bytes(b"fixture")
                path.chmod(0o700)
            wrapper = components / "piper"
            wrapper.write_bytes(runtime._launcher_content(target))
            wrapper.chmod(0o700)
            marker = target / runtime._INCOMPLETE_MARKER
            marker.write_text(runtime.VERSION, encoding="ascii")
            with patch.object(runtime, "install_supported", return_value=True), \
                    patch.object(runtime, "_runtime_tag", return_value="cp314"):
                self.assertTrue(runtime.managed_launcher_usable(wrapper, components, recovering=True))
                (bindir / "piper").unlink()
                self.assertFalse(runtime.managed_launcher_usable(wrapper, components, recovering=True))
                self.assertTrue(marker.is_file())

    def test_public_readiness_waits_for_interrupted_install_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "documents"
            components = root / ".simpleoffice-meta" / "components"
            target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            bindir = target / "bin"
            bindir.mkdir(parents=True)
            for name in ("python", "piper"):
                path = bindir / name
                path.write_bytes(b"fixture")
                path.chmod(0o700)
            wrapper = components / "bin" / "piper"
            runtime._write_manifest(components, wrapper, target)
            marker = target / runtime._INCOMPLETE_MARKER
            before = {p: p.read_bytes() for p in (wrapper, components / "installed.json")}
            with (
                patch.object(runtime, "install_supported", return_value=True),
                patch.object(runtime, "_runtime_tag", return_value="cp314"),
                patch("app.component_runtime.shutil.which", return_value=None),
                patch.object(runtime, "_download") as download,
            ):
                marker.write_text("invalid", encoding="ascii")
                self.assertIsNone(resolve_command("piper", root))
                self.assertEqual("", runtime.installed_version(root))
                self.assertEqual("failed", runtime.install(root))
                self.assertEqual("invalid", marker.read_text(encoding="ascii"))
                marker.write_text(runtime.VERSION, encoding="ascii")
                self.assertIsNone(resolve_command("piper", root))
                self.assertEqual("", runtime.installed_version(root))
                self.assertEqual("ready", runtime.install(root))
                self.assertFalse(marker.exists())
                self.assertEqual(str(wrapper), resolve_command("piper", root))
                self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                download.assert_not_called()
            self.assertEqual(before, {p: p.read_bytes() for p in before})

    @unittest.skipUnless(runtime.os.name == "posix", "POSIX launcher required")
    def test_ambiguous_manifest_is_rejected_by_resolver_version_and_installer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "documents"
            components = root / ".simpleoffice-meta" / "components"
            target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            bindir = target / "bin"
            bindir.mkdir(parents=True)
            for name in ("python", "piper"):
                path = bindir / name
                path.write_bytes(b"fixture")
                path.chmod(0o700)
            wrapper = components / "bin" / "piper"
            runtime._write_manifest(components, wrapper, target)
            manifest_path = components / "installed.json"
            original = manifest_path.read_bytes()
            wrapper_bytes = wrapper.read_bytes()
            records = json.loads(original)["components"]
            record = json.dumps(records["piper"])
            component_map = json.dumps(records)
            invalid = (
                '{"schema":true,"components":' + component_map + '}',
                '{"schema":1.0,"components":' + component_map + '}',
                '{"schema":2,"components":' + component_map + '}',
                '{"components":' + component_map + '}',
                '{"schema":1,"schema":1,"components":' + component_map + '}',
                '{"schema":1,"components":{},"components":' + component_map + '}',
                '{"schema":1,"components":{"piper":{},"piper":' + record + '}}',
                '{"schema":1,"components":{"piper":{"sha256":"old",' + record[1:] + '}}',
            )
            with (
                patch.object(runtime, "install_supported", return_value=True),
                patch.object(runtime, "_runtime_tag", return_value="cp314"),
                patch("app.component_runtime.shutil.which", return_value=None),
                patch.object(runtime, "_download") as download,
            ):
                self.assertEqual(str(wrapper), resolve_command("piper", root))
                self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                for raw in invalid:
                    with self.subTest(raw=raw):
                        manifest_path.write_text(raw, encoding="utf-8")
                        self.assertIsNone(resolve_command("piper", root))
                        self.assertEqual("", runtime.installed_version(root))
                        self.assertEqual("failed", runtime.install(root))
                        with self.assertRaises(ValueError):
                            runtime._write_manifest(components, wrapper, target)
                        self.assertEqual(raw, manifest_path.read_text(encoding="utf-8"))
                        self.assertEqual(wrapper_bytes, wrapper.read_bytes())
                manifest_path.write_bytes(original)
                self.assertEqual(str(wrapper), resolve_command("piper", root))
                self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                download.assert_not_called()

    def test_installed_version_handles_damaged_component_map(self):
        with tempfile.TemporaryDirectory() as directory:
            components = Path(directory) / ".simpleoffice-meta" / "components"
            components.mkdir(parents=True)
            (components / "installed.json").write_text('{"schema": 1, "components": null}')
            self.assertEqual("", runtime.installed_version(directory))

    def test_manifest_is_fixed_to_pypi_linux_wheels_and_explicit_transitive_versions(self):
        wheels = runtime.manifest()
        self.assertEqual(7, len(wheels))
        self.assertEqual(len(wheels), len({wheel.filename for wheel in wheels}))
        self.assertIn("piper-tts==1.8.0", {wheel.requirement for wheel in wheels})
        self.assertIn("onnxruntime==1.32.0", {wheel.requirement for wheel in wheels})
        for wheel in wheels:
            self.assertEqual(64, len(wheel.digest))
            self.assertEqual(wheel.filename, wheel.url.rsplit("/", 1)[-1])
            self.assertEqual("https", urlsplit(wheel.url).scheme)
            self.assertEqual("files.pythonhosted.org", urlsplit(wheel.url).hostname)
            self.assertGreater(wheel.size, 0)

    def test_installer_picks_regular_cp314_binary_wheels_and_refuses_free_threading(self):
        with patch.object(runtime.sys, "version_info", (3, 14, 10)), \
                patch.object(runtime.platform, "system", return_value="Linux"), \
                patch.object(runtime.platform, "machine", return_value="x86_64"), \
                patch.object(runtime.platform, "libc_ver", return_value=("glibc", "2.41")), \
                patch.object(runtime.sysconfig, "get_config_var", return_value=0) as config:
            self.assertTrue(runtime.install_supported())
            self.assertEqual("3.14", runtime.wheel_python_version())
            native = [w.filename for w in runtime.manifest() if w.requirement.startswith(("numpy", "onnxruntime"))]
            self.assertEqual(2, len(native))
            self.assertTrue(all("-cp314-cp314-" in filename for filename in native))
            config.return_value = 1
            self.assertFalse(runtime.install_supported())

    def test_known_cp312_launcher_is_not_advertised_on_a_cp314_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            components = Path(directory) / "components"
            old = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
            (old / "bin").mkdir(parents=True)
            for name in ("python", "piper"):
                (old / "bin" / name).write_text("fixture", encoding="utf-8")
            wrapper = components / "bin" / "piper"
            runtime._write_manifest(components, wrapper, old)
            before = wrapper.read_bytes()
            with patch.object(runtime, "install_supported", return_value=True), \
                    patch.object(runtime, "_runtime_tag", return_value="cp314"):
                self.assertFalse(runtime.managed_launcher_usable(wrapper, components))
            self.assertEqual(before, wrapper.read_bytes())

    def test_x64_managed_launcher_is_not_advertised_on_an_arm64_volume_move(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "documents"
            components = root / ".simpleoffice-meta" / "components"
            old = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            (old / "bin").mkdir(parents=True)
            for name in ("python", "piper"):
                (old / "bin" / name).write_text("fixture", encoding="utf-8")
            wrapper = components / "bin" / "piper"
            runtime._write_manifest(components, wrapper, old)
            (old / "bin" / "python").chmod(0o700)
            before = {p: p.read_bytes() for p in (wrapper, components / "installed.json", old / "bin" / "piper")}
            with (
                patch.object(runtime.platform, "system", return_value="Linux"),
                patch.object(runtime.platform, "libc_ver", return_value=("glibc", "2.36")),
                patch.object(runtime.sys, "version_info", (3, 14)),
                patch.object(runtime.sysconfig, "get_config_var", return_value=0),
                patch("app.component_runtime.shutil.which", return_value=None),
                patch.object(runtime.platform, "machine", return_value="x86_64") as architecture,
            ):
                self.assertEqual(str(wrapper), resolve_command("piper", root))
                self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                architecture.return_value = "aarch64"
                self.assertIsNone(resolve_command("piper", root))
                self.assertEqual("", runtime.installed_version(root))
                architecture.return_value = "x86_64"
                self.assertEqual(str(wrapper), resolve_command("piper", root))
                self.assertEqual(runtime.VERSION, runtime.installed_version(root))
            self.assertEqual(before, {p: p.read_bytes() for p in before})

    def test_missing_managed_cli_is_not_ready_even_after_interrupted_install(self):
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "documents"
                components = root / ".simpleoffice-meta" / "components"
                target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
                (target / "bin").mkdir(parents=True)
                (target / "bin" / "python").write_text("fixture", encoding="utf-8")
                (target / "bin" / "python").chmod(0o700)
                wrapper = components / "bin" / "piper"
                runtime._write_manifest(components, wrapper, target)
                marker = target / runtime._INCOMPLETE_MARKER
                if interrupted:
                    marker.write_text(runtime.VERSION, encoding="ascii")
                before = {p: p.read_bytes() for p in (wrapper, components / "installed.json")}
                with (
                    patch.object(runtime, "install_supported", return_value=True),
                    patch.object(runtime, "_runtime_tag", return_value="cp314"),
                    patch("app.component_runtime.shutil.which", return_value=None),
                    patch.object(runtime, "_download") as download,
                ):
                    self.assertIsNone(resolve_command("piper", root))
                    self.assertEqual("", runtime.installed_version(root))
                    self.assertEqual("failed", runtime.install(root))
                    self.assertEqual(interrupted, marker.exists())
                    self.assertEqual(before, {p: p.read_bytes() for p in before})
                    (target / "bin" / "piper").write_text("fixture", encoding="utf-8")
                    self.assertEqual("ready", runtime.install(root))
                    self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                    self.assertEqual(str(wrapper), resolve_command("piper", root))
                    self.assertFalse(marker.exists())
                    download.assert_not_called()

    @unittest.skipUnless(runtime.os.name == "posix", "POSIX file permissions required")
    def test_managed_launcher_requires_usable_permissions(self):
        for interrupted in (False, True):
            with self.subTest(interrupted=interrupted), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / "documents"
                components = root / ".simpleoffice-meta" / "components"
                target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
                bindir = target / "bin"
                bindir.mkdir(parents=True)
                python, cli = bindir / "python", bindir / "piper"
                python.write_text("#!/bin/sh\nexec /bin/sh \"$@\"\n", encoding="utf-8")
                python.chmod(0o700)
                cli.write_text('printf "fixture\\n"\n', encoding="utf-8")
                cli.chmod(0o600)
                wrapper = components / "bin" / "piper"
                runtime._write_manifest(components, wrapper, target)
                marker = target / runtime._INCOMPLETE_MARKER
                denied = [(wrapper, 0o600), (python, 0o600)]
                if runtime.os.geteuid() != 0:
                    denied.append((cli, 0))
                before = {p: p.read_bytes() for p in (wrapper, components / "installed.json", python, cli)}
                with (
                    patch.object(runtime, "install_supported", return_value=True),
                    patch.object(runtime, "_runtime_tag", return_value="cp314"),
                    patch("app.component_runtime.shutil.which", return_value=None),
                    patch.object(runtime, "_download") as download,
                ):
                    for path, mode in denied:
                        with self.subTest(path=path.name):
                            if interrupted:
                                marker.write_text(runtime.VERSION, encoding="ascii")
                            original_mode = path.stat().st_mode & 0o777
                            path.chmod(mode)
                            try:
                                with self.assertRaises((PermissionError, subprocess.CalledProcessError)):
                                    subprocess.check_output([wrapper], stderr=subprocess.DEVNULL)
                                self.assertIsNone(resolve_command("piper", root))
                                self.assertEqual("", runtime.installed_version(root))
                                self.assertEqual("failed", runtime.install(root))
                                self.assertEqual(interrupted, marker.exists())
                                self.assertEqual(mode, path.stat().st_mode & 0o777)
                            finally:
                                path.chmod(original_mode)
                            self.assertEqual(before, {p: p.read_bytes() for p in before})
                            self.assertEqual("ready", runtime.install(root))
                            self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                            self.assertEqual(str(wrapper), resolve_command("piper", root))
                            self.assertEqual(b"fixture\n", subprocess.check_output([wrapper]))
                            self.assertFalse(marker.exists())
                    download.assert_not_called()

    @unittest.skipUnless(runtime.os.name == "posix", "POSIX launcher required")
    def test_managed_launcher_rejects_empty_runtime_files(self):
        with tempfile.TemporaryDirectory() as directory:
            components = Path(directory)
            target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            bindir = target / "bin"
            bindir.mkdir(parents=True)
            python, cli = bindir / "python", bindir / "piper"
            python.write_text('#!/bin/sh\nexec /bin/sh "$@"\n', encoding="utf-8")
            python.chmod(0o700)
            cli.write_text('printf "fixture\\n"\n', encoding="utf-8")
            wrapper = components / "bin" / "piper"
            wrapper.parent.mkdir()
            wrapper.write_bytes(runtime._launcher_content(target))
            wrapper.chmod(0o700)
            with (patch.object(runtime, "install_supported", return_value=True),
                  patch.object(runtime, "_runtime_tag", return_value="cp314")):
                self.assertTrue(runtime.managed_launcher_usable(wrapper, components))
                self.assertEqual(b"fixture\n", subprocess.check_output([wrapper], timeout=5))
                for path in (python, cli):
                    with self.subTest(path=path.name):
                        original = path.read_bytes()
                        path.write_bytes(b"")
                        try:
                            self.assertFalse(runtime.managed_launcher_usable(wrapper, components))
                            self.assertEqual(b"", path.read_bytes())
                        finally:
                            path.write_bytes(original)
                self.assertTrue(runtime.managed_launcher_usable(wrapper, components))
                self.assertEqual(b"fixture\n", subprocess.check_output([wrapper], timeout=5))

    @unittest.skipUnless(runtime.os.name == "posix", "POSIX launcher and symlinks required")
    def test_managed_launcher_rejects_relocated_bin_and_cli_but_allows_venv_python_link(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            components = root / "components"
            target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            bindir = target / "bin"
            bindir.mkdir(parents=True)
            interpreter = root / "python"
            interpreter.write_text('#!/bin/sh\nexec /bin/sh "$@"\n', encoding="utf-8")
            interpreter.chmod(0o700)
            (bindir / "python").symlink_to(interpreter)
            cli = bindir / "piper"
            cli.write_text('printf "fixture\\n"\n', encoding="utf-8")
            wrapper = components / "bin" / "piper"
            wrapper.parent.mkdir()
            wrapper.write_bytes(runtime._launcher_content(target))
            wrapper.chmod(0o700)
            with (patch.object(runtime, "install_supported", return_value=True),
                  patch.object(runtime, "_runtime_tag", return_value="cp314")):
                self.assertTrue(runtime.managed_launcher_usable(wrapper, components))
                self.assertEqual(b"fixture\n", subprocess.check_output([wrapper], timeout=5))
                outside_cli = root / "foreign-piper"
                cli.rename(outside_cli)
                cli.symlink_to(outside_cli)
                with self.subTest(path="cli"):
                    self.assertFalse(runtime.managed_launcher_usable(wrapper, components))
                self.assertTrue(cli.is_symlink())
                cli.unlink()
                outside_cli.rename(cli)
                outside_bin = root / "foreign-bin"
                bindir.rename(outside_bin)
                bindir.symlink_to(outside_bin, target_is_directory=True)
                with self.subTest(path="bin"):
                    self.assertFalse(runtime.managed_launcher_usable(wrapper, components))
                self.assertTrue(bindir.is_symlink())
                bindir.unlink()
                outside_bin.rename(bindir)
                self.assertTrue(runtime.managed_launcher_usable(wrapper, components))
                self.assertEqual(b"fixture\n", subprocess.check_output([wrapper], timeout=5))


    @unittest.skipUnless(runtime.os.name == "posix", "POSIX symlinks required")
    def test_installed_version_rejects_relocated_wrapper_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "documents"
            components = root / ".simpleoffice-meta" / "components"
            target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
            (target / "bin").mkdir(parents=True)
            python = target / "bin" / "python"
            python.write_text("fixture", encoding="utf-8")
            python.chmod(0o700)
            (target / "bin" / "piper").write_text("fixture", encoding="utf-8")
            wrapper = components / "bin" / "piper"
            wrapper.parent.mkdir()
            wrapper.write_bytes(runtime._launcher_content(target))
            wrapper.chmod(0o700)
            manifest = components / "installed.json"
            manifest.write_text(json.dumps({"schema": 1, "components": {"piper": {
                "filename": "piper", "path": "bin/piper", "version": runtime.VERSION,
                "sha256": sha256(wrapper.read_bytes()).hexdigest(),
            }}}), encoding="utf-8")
            before = manifest.read_bytes(), wrapper.read_bytes()
            with (patch.object(runtime, "install_supported", return_value=True),
                  patch.object(runtime, "_runtime_tag", return_value="cp314")):
                self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                relocated = Path(directory) / "foreign-bin"
                wrapper.parent.rename(relocated)
                wrapper.parent.symlink_to(relocated, target_is_directory=True)
                self.assertEqual("", runtime.installed_version(root))
                self.assertTrue(wrapper.parent.is_symlink())
                self.assertEqual(before, (manifest.read_bytes(), wrapper.read_bytes()))
                wrapper.parent.unlink()
                relocated.rename(wrapper.parent)
                self.assertEqual(runtime.VERSION, runtime.installed_version(root))
                self.assertEqual(before, (manifest.read_bytes(), wrapper.read_bytes()))

    def test_installer_refuses_unsupported_windows_runtime(self):
        with patch.object(runtime.platform, "system", return_value="Windows"):
            self.assertFalse(runtime.install_supported())


class PiperWheelDownloadTests(unittest.TestCase):
    def test_fixed_wheel_download_verifies_bytes_and_restricts_mode(self):
        data = b"trusted wheel bytes"
        wheel = runtime.Wheel(
            "fixture.whl", len(data), sha256(data).hexdigest(),
            "https://files.pythonhosted.org/packages/fixture.whl", "fixture==1",
        )
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / wheel.filename
            response = _Response(data)
            runtime._download(wheel, target, runtime.time.monotonic() + 5,
                              opener=lambda *_args, **_kwargs: response)
            self.assertEqual(data, target.read_bytes())
            self.assertEqual(0o600, target.stat().st_mode & 0o777)

    def test_wrong_sha256_is_rejected(self):
        data = b"changed wheel bytes"
        wheel = runtime.Wheel(
            "fixture.whl", len(data), "0" * 64,
            "https://files.pythonhosted.org/packages/fixture.whl", "fixture==1",
        )
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / wheel.filename
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                runtime._download(wheel, target, runtime.time.monotonic() + 5,
                                  opener=lambda *_args, **_kwargs: _Response(data))

    def test_redirect_cannot_leave_fixed_pypi_wheel_host(self):
        from urllib.request import Request

        handler = runtime._TrustedRedirects()
        request = Request("https://files.pythonhosted.org/packages/fixture.whl")
        with self.assertRaisesRegex(ValueError, "Untrusted"):
            handler.redirect_request(request, None, 302, "Found", {},
                                     "https://attacker.example/fixture.whl")

    def test_cancel_before_download_does_not_open_network(self):
        from threading import Event

        wheel = runtime.manifest()[0]
        event = Event()
        event.set()
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(InterruptedError):
                runtime._download(wheel, Path(temporary) / wheel.filename,
                                  runtime.time.monotonic() + 5, cancel_event=event,
                                  opener=lambda *_args, **_kwargs: self.fail("unexpected network request"))


class ManagedPiperCommandTests(unittest.TestCase):
    def setUp(self):
        tag = patch.object(runtime, "_runtime_tag", return_value="cp312")
        tag.start()
        self.addCleanup(tag.stop)

    def test_install_retry_recovers_crash_after_launcher_replace_before_manifest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "documents"
            components = root / ".simpleoffice-meta" / "components"
            runtime_dir = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
            runtime_dir.mkdir(parents=True)
            (runtime_dir / runtime._INCOMPLETE_MARKER).write_text(runtime.VERSION, encoding="ascii")
            wrapper = components / "bin" / "piper"
            wrapper.parent.mkdir()
            wrapper.write_bytes(runtime._launcher_content(runtime_dir))
            wrapper.chmod(0o700)
            calls = []

            def download(_wheel, destination, _deadline, **_kwargs):
                destination.write_bytes(b"fixture wheel payload")

            def run(args, **_kwargs):
                calls.append(list(args))
                if args[1:3] == ["-m", "venv"]:
                    staged = Path(args[3])
                    (staged / "bin").mkdir(parents=True)
                    (staged / "bin" / "python").write_text("fixture python", encoding="utf-8")
                    (staged / "bin" / "piper").write_text("fixture cli", encoding="utf-8")

            with patch.object(runtime, "install_supported", return_value=True), \
                    patch.object(runtime, "_download", side_effect=download), \
                    patch.object(runtime, "_run", side_effect=run):
                self.assertEqual("ready", runtime.install(root))
            self.assertEqual(4, len(calls))
            self.assertTrue(runtime._managed_wrapper(components)[0])
            self.assertFalse((runtime_dir / runtime._INCOMPLETE_MARKER).exists())

    def test_interrupted_abi_upgrade_keeps_verified_previous_launcher_and_allows_retry(self):
        for state in ("before-launcher", "after-launcher", "unexpected-launcher"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as temporary:
                components = Path(temporary)
                previous = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
                target = components / f"piper-{runtime.VERSION}-cp314-linux-x86_64"
                previous.mkdir()
                (previous / "keep").write_text("do not remove old runtime")
                target.mkdir()
                (target / runtime._INCOMPLETE_MARKER).write_text(runtime.VERSION, encoding="ascii")
                wrapper = components / "bin" / "piper"
                runtime._write_manifest(components, wrapper, previous)
                manifest = (components / "installed.json").read_bytes()
                if state == "after-launcher":
                    wrapper.write_bytes(runtime._launcher_content(target))
                elif state == "unexpected-launcher":
                    wrapper.write_bytes(b"unknown executable")
                expected = "failed" if state == "unexpected-launcher" else "retry"
                self.assertEqual(expected, runtime._recover_interrupted_install(components, target))
                self.assertTrue((previous / "keep").is_file())
                self.assertEqual(manifest, (components / "installed.json").read_bytes())
                if expected == "retry":
                    self.assertFalse(target.exists())
                    self.assertEqual(runtime._launcher_content(previous), wrapper.read_bytes())
                    self.assertEqual(wrapper, runtime._managed_wrapper(components)[0])
                else:
                    self.assertTrue(target.is_dir())
                    self.assertEqual(b"unknown executable", wrapper.read_bytes())

    def test_install_promotes_only_after_offline_dependency_and_cli_checks(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "documents"
            components = root / ".simpleoffice-meta" / "components"
            orphan = components / ".piper-install-stage-abandoned"
            (orphan / "wheels").mkdir(parents=True)
            (orphan / "wheels" / "partial.whl").write_bytes(b"partial download")
            calls = []

            def download(wheel, destination, _deadline, **_kwargs):
                destination.write_bytes(b"fixture wheel payload")

            def run(args, **_kwargs):
                calls.append(list(args))
                if args[1:3] == ["-m", "venv"]:
                    runtime_dir = Path(args[3])
                    (runtime_dir / "bin").mkdir(parents=True)
                    (runtime_dir / "bin" / "python").write_text("fixture python", encoding="utf-8")
                    (runtime_dir / "bin" / "piper").write_text("fixture cli", encoding="utf-8")
                if "pip" in args and "install" in args:
                    self.assertIn("--no-index", args)
                    self.assertIn("--no-deps", args)
                    self.assertIn("--require-hashes", args)
                if args[-1:] == ["--help"]:
                    self.assertFalse((root / ".simpleoffice-meta" / "components" / "bin" / "piper").exists())

            with patch.object(runtime, "install_supported", return_value=True), \
                    patch.object(runtime, "_download", side_effect=download) as downloader, \
                    patch.object(runtime, "_run", side_effect=run):
                self.assertEqual("ready", runtime.install(root))

            self.assertEqual(len(runtime.manifest()), downloader.call_count)
            self.assertEqual(4, len(calls))
            self.assertFalse(orphan.exists(), "restart cleanup should reclaim abandoned staging files")
            wrapper, record = runtime._managed_wrapper(components)
            self.assertIsNotNone(wrapper)
            self.assertEqual(runtime.VERSION, record["version"])
            self.assertFalse((components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
                              / runtime._INCOMPLETE_MARKER).exists())

    def test_cancellation_during_offline_pip_install_does_not_promote_runtime(self):
        from threading import Event

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "documents"
            event = Event()

            def download(_wheel, destination, _deadline, **_kwargs):
                destination.write_bytes(b"fixture wheel payload")

            def run(args, **_kwargs):
                if args[1:3] == ["-m", "venv"]:
                    runtime_dir = Path(args[3])
                    (runtime_dir / "bin").mkdir(parents=True)
                    (runtime_dir / "bin" / "python").write_text("fixture python", encoding="utf-8")
                elif "pip" in args and "install" in args:
                    event.set()
                    raise InterruptedError("cancelled during install")

            with patch.object(runtime, "install_supported", return_value=True), \
                    patch.object(runtime, "_download", side_effect=download), \
                    patch.object(runtime, "_run", side_effect=run):
                self.assertEqual("cancelled", runtime.install(root, cancel_event=event))
            components = root / ".simpleoffice-meta" / "components"
            self.assertFalse((components / f"piper-{runtime.VERSION}-cp312-linux-x86_64").exists())
            self.assertFalse((components / "bin" / "piper").exists())

    def test_installer_rejects_oversized_manifest_bound_launcher_without_reading(self):
        with tempfile.TemporaryDirectory() as temporary:
            components = Path(temporary)
            wrapper = components / "bin" / "piper"
            wrapper.parent.mkdir()
            for size in (4096, 4097):
                with self.subTest(size=size):
                    data = b"x" * size
                    wrapper.write_bytes(data)
                    record = {"filename": "piper", "path": "bin/piper", "version": runtime.VERSION,
                              "sha256": sha256(data).hexdigest()}
                    manifest = components / "installed.json"
                    manifest.write_text(json.dumps({"schema": 1, "components": {"piper": record}}),
                                        encoding="utf-8")
                    if size == 4096:
                        self.assertEqual((wrapper, record), runtime._managed_wrapper(components))
                    else:
                        with patch.object(Path, "read_bytes", side_effect=AssertionError("oversized read")):
                            self.assertEqual((None, None), runtime._managed_wrapper(components))
                    self.assertEqual(data, wrapper.read_bytes())
                    self.assertEqual(record, json.loads(manifest.read_text(encoding="utf-8"))["components"]["piper"])

    def test_component_resolver_accepts_only_hash_matched_managed_wrapper(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "documents"
            components = root / ".simpleoffice-meta" / "components"
            bindir = components / "bin"
            bindir.mkdir(parents=True)
            wrapper = bindir / "piper"
            wrapper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            wrapper.chmod(0o700)
            (components / "installed.json").write_text(
                '{"schema":1,"components":{"piper":{"filename":"piper",'
                '"sha256":"' + sha256(wrapper.read_bytes()).hexdigest() + '"}}}',
                encoding="utf-8",
            )
            with patch("app.component_runtime.shutil.which", return_value=None):
                self.assertEqual(str(wrapper), resolve_command("piper", root))
                wrapper.write_text("#!/bin/sh\nexit 5\n", encoding="utf-8")
                self.assertIsNone(resolve_command("piper", root))

    def test_managed_launcher_uses_relative_runtime_path_after_data_root_moves(self):
        with tempfile.TemporaryDirectory() as temporary:
            original = Path(temporary) / "old-documents"
            components = original / ".simpleoffice-meta" / "components"
            runtime_dir = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
            binary_dir = runtime_dir / "bin"
            binary_dir.mkdir(parents=True)
            fake_python = binary_dir / "python"
            fake_python.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\n", encoding="utf-8")
            fake_python.chmod(0o700)
            (binary_dir / "piper").write_text("fixture cli\n", encoding="utf-8")
            wrapper = components / "bin" / "piper"
            runtime._write_manifest(components, wrapper, runtime_dir)
            new_root = Path(temporary) / "moved-documents"
            shutil.move(str(original), str(new_root))
            with (
                patch("app.component_runtime.shutil.which", return_value=None),
                patch.object(runtime, "install_supported", return_value=True),
                patch.object(runtime, "_runtime_tag", return_value="cp312"),
            ):
                resolved = resolve_command("piper", new_root)
                output = subprocess.check_output([resolved, "--version"], text=True)
            self.assertIn(str(runtime_dir.name), output)
            self.assertIn("--version", output)

    def test_manifest_write_failure_rolls_back_new_wrapper(self):
        with tempfile.TemporaryDirectory() as temporary:
            components = Path(temporary) / "components"
            components.mkdir()
            runtime_dir = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
            wrapper = components / "bin" / "piper"
            with patch.object(runtime, "_atomic_write_manifest", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    runtime._write_manifest(components, wrapper, runtime_dir)
            self.assertFalse(wrapper.exists())
            self.assertFalse((components / "installed.json").exists())

    def test_manifest_write_failure_restores_previous_managed_wrapper(self):
        with tempfile.TemporaryDirectory() as temporary:
            components = Path(temporary) / "components"
            components.mkdir()
            runtime_dir = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
            wrapper = components / "bin" / "piper"
            runtime._write_manifest(components, wrapper, runtime_dir)
            previous = wrapper.read_bytes()
            with patch.object(runtime, "_atomic_write_manifest", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    runtime._write_manifest(components, wrapper, runtime_dir)
            self.assertEqual(previous, wrapper.read_bytes())
            self.assertTrue(runtime._managed_wrapper(components)[0])

    def test_dangling_manifest_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            components = Path(temporary) / "components"
            components.mkdir()
            (components / "installed.json").symlink_to(components / "missing.json")
            with self.assertRaisesRegex(ValueError, "Invalid managed component manifest"):
                runtime._manifest_state(components)

    def test_manifest_legacy_temp_symlink_cannot_change_its_target(self):
        with tempfile.TemporaryDirectory() as temporary:
            components = Path(temporary) / "components"
            components.mkdir()
            protected = Path(temporary) / "protected.json"
            protected.write_text("keep this file", encoding="utf-8")
            (components / "installed.json.tmp").symlink_to(protected)
            runtime_dir = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
            runtime._write_manifest(components, components / "bin" / "piper", runtime_dir)
            self.assertEqual("keep this file", protected.read_text(encoding="utf-8"))
            self.assertTrue((components / "installed.json.tmp").is_symlink())

    def test_only_installer_marked_runtime_can_be_discarded_for_retry(self):
        with tempfile.TemporaryDirectory() as temporary:
            components = Path(temporary) / "components"
            marked = components / f"piper-{runtime.VERSION}-cp312-linux-x86_64"
            marked.mkdir(parents=True)
            (marked / runtime._INCOMPLETE_MARKER).write_text(runtime.VERSION, encoding="ascii")
            self.assertTrue(runtime._discard_incomplete_runtime(marked))
            self.assertFalse(marked.exists())

            unmanaged = components / "unmanaged-runtime"
            unmanaged.mkdir()
            self.assertFalse(runtime._discard_incomplete_runtime(unmanaged))
            self.assertTrue(unmanaged.is_dir())


if __name__ == "__main__":
    unittest.main()

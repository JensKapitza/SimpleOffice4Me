"""Regression coverage for platform-specific desktop OCR runtime dependencies."""
from __future__ import annotations

import sys
import tomllib
import unittest
from pathlib import Path

from packaging.requirements import Requirement


class DesktopOcrDependenciesTests(unittest.TestCase):
    def test_onnxruntime_wheel_selection_per_platform(self):
        project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
        requirements = [Requirement(value) for value in project["project"]["optional-dependencies"]["ocr"]]
        onnx = [req for req in requirements if req.name == "onnxruntime"]
        self.assertEqual(1, len(onnx))
        for platform, machine, expected in (
            ("darwin", "arm64", "1.32.0"),
            ("linux", "x86_64", "1.32.0"),
            ("win32", "AMD64", "1.32.0"),
        ):
            with self.subTest(platform=platform, machine=machine):
                environment = {"sys_platform": platform, "platform_machine": machine, "extra": "ocr"}
                selected = [
                    str(req.specifier)
                    for req in onnx
                    if req.marker is None or req.marker.evaluate(environment)
                ]
                self.assertEqual(["==" + expected], selected)

    def test_cryptography_platform_pins(self):
        project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
        requirements = [Requirement(value) for value in project["project"]["dependencies"]]
        crypto = [req for req in requirements if req.name == "cryptography"]
        self.assertEqual(1, len(crypto))
        for platform, machine, expected in (
            ("darwin", "arm64", "<52,>=50.0.2"),
            ("linux", "x86_64", "<52,>=50.0.2"),
        ):
            with self.subTest(platform=platform, machine=machine):
                environment = {"sys_platform": platform, "platform_machine": machine}
                selected = [
                    str(req.specifier)
                    for req in crypto
                    if req.marker is None or req.marker.evaluate(environment)
                ]
                self.assertEqual([expected], selected)

    def test_rapidocr_remains_enabled(self):
        project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIn("rapidocr==3.10.0", project["project"]["optional-dependencies"]["ocr"])

    def test_electron_intel_macos_requires_native_installer_and_runtime_checks(self):
        workflows = Path(__file__).resolve().parents[1] / ".github/workflows"
        electron = (workflows / "desktop-build.yml").read_text(encoding="utf-8")
        for value in ("os: macos-15-intel", "artifact: macos-x64", "macos-x64) expected=x64",
                      'lipo "$bundle/Contents/MacOS/SimpleOffice4Me" -verify_arch x86_64',
                      'lipo "$bundle/Contents/Resources/backend/simpleoffice-python" -verify_arch x86_64',
                      "smoke-macos.cjs", "SimpleOffice4Me-macos-x64.dmg"):
            with self.subTest(value=value):
                self.assertIn(value, electron)
        self.assertNotIn("macos-15-intel", (workflows / "tauri-desktop-crossplatform.yml").read_text())

    def test_intel_only_omits_native_ocr_and_uses_current_source_cryptography(self):
        import runpy
        root = Path(__file__).resolve().parents[1]
        builder = runpy.run_path(str(root / "desktop/python-setup/build_backend.py"))
        intel = builder["is_intel_macos"]
        settings = builder["backend_install_args"]
        self.assertTrue(intel("darwin", "x86_64"))
        for system, machine in (("darwin", "arm64"), ("linux", "x86_64"), ("win32", "AMD64")):
            self.assertFalse(intel(system, machine))
        self.assertEqual(("--no-binary=cryptography", str(root)), settings(True))
        self.assertEqual(("--only-binary=cryptography", f"{root}[ocr]"), settings(False))

    def test_electron_macos_installer_uses_bash_32_compatible_dmg_discovery(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/desktop-build.yml").read_text(encoding="utf-8")
        self.assertIn("set -- desktop/electron/dist/*.dmg", workflow)
        self.assertNotIn("mapfile -t dmgs", workflow)
        self.assertIn("Verified macOS %s DMG size", workflow)

    def test_electron_workflow_uploads_only_final_linux_and_windows_packages(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/desktop-build.yml").read_text(encoding="utf-8")
        self.assertNotIn("path: desktop/electron/dist/**", workflow)
        for value in (
            "path: artifacts/linux-deb/*",
            "path: artifacts/windows-installer/*",
            "path: artifacts/windows-portable/*",
            "name: simpleoffice4me-linux-appimage-installable",
        ):
            with self.subTest(value=value):
                self.assertIn(value, workflow)


if __name__ == "__main__":
    unittest.main()

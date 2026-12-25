"""Classify actual Electron startup diagnostics without launching a GUI."""
import importlib.util
import tempfile
import unittest
from pathlib import Path


class LinuxStartupDiagnosisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "desktop/ci/smoke-linux-quick-reveal.py"
        spec = importlib.util.spec_from_file_location("smoke_linux_quick_reveal", source)
        cls.smoke = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.smoke)

    def test_appimage_input_is_distinct_from_unpacked_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "SimpleOffice4Me-Linux-x86_64.AppImage"
            artifact.write_bytes(b"synthetic fixture")
            artifact.chmod(0o700)
            binary = root / "simpleoffice4me"
            binary.write_bytes(b"synthetic fixture")
            binary.chmod(0o700)
            env = {}
            with self.assertRaises(RuntimeError):
                self.smoke.configure_packaged_input(artifact, env)
            with self.assertRaises(RuntimeError):
                self.smoke.configure_packaged_input(binary, env, appimage=True)
            self.assertEqual("appimage-extract-and-run", self.smoke.configure_packaged_input(artifact, env, appimage=True))
            self.assertEqual("1", env["APPIMAGE_EXTRACT_AND_RUN"])
            (root / "resources").mkdir()
            (root / "resources/app.asar").touch()
            self.assertEqual("linux-unpacked", self.smoke.configure_packaged_input(binary, {}))

    def test_exact_appimage_smoke_is_required_before_artifact_upload(self):
        workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/desktop-build.yml").read_text()
        step = workflow.split("      - name: Start exact installable Linux AppImage", 1)[1]
        step = step.split("      - name: Upload installable Linux AppImage", 1)[0]
        self.assertIn("if: matrix.artifact == 'linux'", step)
        self.assertEqual(2, step.count('sha256sum --check "$appimage.sha256"'))
        self.assertIn('smoke-linux-quick-reveal.py --appimage "$appimage"', step)
        self.assertNotIn("continue-on-error", step)

    def test_startup_error_variants_keep_failure_classification(self):
        cases = (
            ("Python backend start failed", "backend-start"),
            ("Python-Backend antwortet nicht", "backend-start"),
            ("Python-Backend wurde nicht innerhalb des Startlimits bereit.", "backend-start"),
            ("Python-Backend wurde nicht innerhalb des Startlimits bereit. Letzte HTTP-Antwort: 404.", "backend-start"),
            ("No usable sandbox", "runner-sandbox"),
            ("error while loading shared libraries: libfoo.so.1", "shared-library:libfoo.so.1"),
            ("Traceback (most recent call last)", "backend-traceback"),
            ("Missing X server", "runner-display"),
            ("Unrelated diagnostic", "unclassified"),
        )
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "electron.log"
            for message, expected in cases:
                with self.subTest(message=message):
                    log.write_text(message, encoding="utf-8")
                    self.assertEqual(self.smoke.startup_failure_kind(log), expected)


if __name__ == "__main__":
    unittest.main()

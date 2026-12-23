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

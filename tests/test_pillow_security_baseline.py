"""Keep the APK security floor and its build inputs aligned."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PillowSecurityBaselineTests(unittest.TestCase):
    def test_security_floor_is_consistent_across_runtime_and_apk_inputs(self):
        expected = {
            "pyproject.toml": "Pillow>=13.1.0,<14",
            "setup.py": "Pillow>=13.1.0,<14",
            "start.sh": '"Pillow": ">=13.1.0,<14"',
            "android/apk/app/build.gradle": "Pillow==13.1.0",
            "requirements-ci-android-apk.in": "Pillow==13.1.0",
            "requirements-ci-android-apk.txt": "pillow==13.1.0",
            "tools/android_apk_python_sbom.py": 'Version("13.1.0")',
            ".github/workflows/android-native-wheels.yml": "--branch 13.1.0",
        }
        for path, pin in expected.items():
            with self.subTest(path=path):
                self.assertIn(pin, (ROOT / path).read_text(encoding="utf-8"))

    def test_host_lock_remains_hash_checked_and_wheel_only(self):
        lock = (ROOT / "requirements-ci-android-apk.txt").read_text(encoding="utf-8")
        self.assertIn("97465538775f73884e695ea5c8ced4bbd7326ca4b54ba693d3f1079a60664f98", lock)
        workflow = (ROOT / ".github/workflows/android-apk-build.yml").read_text(encoding="utf-8")
        self.assertIn("--require-hashes --only-binary=:all: -r requirements-ci-android-apk.txt", workflow)

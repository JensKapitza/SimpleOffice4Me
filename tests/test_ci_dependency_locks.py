"""Keep direct CI requirements in their hash-locked installation inputs."""
import re
import unittest
from pathlib import Path


class CiDependencyLocksTests(unittest.TestCase):
    def test_direct_pins_are_hash_locked(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("browser", "ruff", "pip", "android-wheels", "headless-screen", "android-staged-picker"):
            stem = root / f"requirements-ci-{name}"
            pins = [line.strip() for line in stem.with_suffix(".in").read_text(encoding="utf-8").splitlines()
                    if line.strip() and not line.lstrip().startswith("#")]
            locked = re.findall(
                r"^([^\s#\\]+==[^\s\\]+)[ \t]*\\\n[ \t]+--hash=sha256:[0-9a-f]{64}(?=\s|$)",
                stem.with_suffix(".txt").read_text(encoding="utf-8"), re.MULTILINE,
            )
            self.assertTrue(pins, name)
            for pin in pins:
                with self.subTest(lock=name, pin=pin):
                    self.assertEqual(1, locked.count(pin))

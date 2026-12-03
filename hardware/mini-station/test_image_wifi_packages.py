import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from image_wifi_packages import inventory


class ImageWifiPackageTests(unittest.TestCase):
    def test_only_installed_packages_from_allowlist_are_reported(self):
        fixture = ("Package: unrelated\nStatus: install ok installed\nVersion: 999\n"
                   "Description: private-fixture\n\n"
                   "Package: iw\nStatus: hold ok installed\nVersion: 6.9-1\n\n"
                   "Package: firmware-brcm80211\nStatus: deinstall ok config-files\nVersion: 123\n\n"
                   "Package: raspi-firmware\nStatus: install ok installed\nVersion: 1:2026+ds-1~example\n\n"
                   "Package: network-manager\nStatus: install ok installed\nVersion: 1.52.1-1\n\n"
                   "Package: wpasupplicant\nStatus: install ok installed\nVersion: 2:2.10-24\n\n"
                   "Package: iwd\nStatus: deinstall ok config-files\nVersion: 3.8-1\n")
        expected = {"schema": 1, "source": "image-dpkg-status", "packages": {
            "iw": "6.9-1", "firmware-brcm80211": None, "raspi-firmware": "1:2026+ds-1~example",
            "hostapd": None, "iwd": None, "network-manager": "1.52.1-1", "wpasupplicant": "2:2.10-24",
        }}
        self.assertEqual(expected, inventory(fixture))
        script = Path(__file__).resolve().with_name("image_wifi_packages.py")
        with TemporaryDirectory() as workdir:
            result = subprocess.run([sys.executable, "-I", str(script)], input=fixture, cwd=workdir,
                                    text=True, capture_output=True, check=True, timeout=5)
        self.assertEqual(expected, json.loads(result.stdout))
        self.assertNotIn("private-fixture", result.stdout)

    def test_empty_invalid_or_duplicate_target_fails(self):
        good = "Package: iw\nStatus: install ok installed\nVersion: 6.9"
        for fixture in ("", "Package: iw\nVersion: none", good + "\n\n" + good, good + " /path"):
            with self.subTest(fixture=fixture), self.assertRaises(ValueError):
                inventory(fixture)

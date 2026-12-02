import subprocess
import sys
import unittest

from image_wifi_packages import inventory


class ImageWifiPackageTests(unittest.TestCase):
    def test_only_installed_packages_from_allowlist_are_reported(self):
        fixture = ("Package: unrelated\nStatus: install ok installed\nVersion: 999\n"
                   "Description: private-fixture\n\n"
                   "Package: iw\nStatus: hold ok installed\nVersion: 6.9-1\n\n"
                   "Package: firmware-brcm80211\nStatus: deinstall ok config-files\nVersion: 123\n\n"
                   "Package: raspi-firmware\nStatus: install ok installed\nVersion: 1:2026+ds-1~example\n")
        expected = {"schema": 1, "source": "image-dpkg-status", "packages": {
            "iw": "6.9-1", "firmware-brcm80211": None, "raspi-firmware": "1:2026+ds-1~example",
        }}
        self.assertEqual(expected, inventory(fixture))
        result = subprocess.run([sys.executable, "-I", "image_wifi_packages.py"], input=fixture,
                                text=True, capture_output=True, check=True, timeout=5)
        self.assertNotIn("private-fixture", result.stdout)

    def test_empty_invalid_or_duplicate_target_fails(self):
        good = "Package: iw\nStatus: install ok installed\nVersion: 6.9"
        for fixture in ("", "Package: iw\nVersion: none", good + "\n\n" + good, good + " /path"):
            with self.subTest(fixture=fixture), self.assertRaises(ValueError):
                inventory(fixture)

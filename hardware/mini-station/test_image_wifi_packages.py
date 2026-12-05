import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from image_wifi_packages import COCKPIT_PACKAGES, CSI_PACKAGES, cockpit_inventory, csi_inventory, inventory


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

    def test_cockpit_manifest_needs_all_installed_components_and_masked_socket(self):
        def entry(name, status="install ok installed"):
            return f"Package: {name}\nStatus: {status}\nVersion: 337-1+deb13u2\n"

        fixture = "\n".join(entry(name) for name in COCKPIT_PACKAGES)
        expected = {"schema": 1, "source": "image-dpkg-status", "socket": "masked",
                    "packages": dict.fromkeys(COCKPIT_PACKAGES, "337-1+deb13u2")}
        self.assertEqual(expected, cockpit_inventory(fixture, "/dev/null"))
        for bad in ("", "cockpit.socket", "/usr/lib/systemd/system/cockpit.socket"):
            with self.subTest(socket=bad), self.assertRaises(ValueError):
                cockpit_inventory(fixture, bad)
        missing = "\n".join(entry(name) for name in COCKPIT_PACKAGES if name != "cockpit-ws")
        for bad in (missing, missing + "\n" + entry("cockpit-ws", "deinstall ok config-files")):
            with self.subTest(database=bad), self.assertRaises(ValueError):
                cockpit_inventory(bad, "/dev/null")
        script = Path(__file__).resolve().with_name("image_wifi_packages.py")
        result = subprocess.run([sys.executable, "-I", str(script), "--cockpit-socket-mask", "/dev/null"],
                                input=fixture, text=True, capture_output=True, check=True, timeout=5)
        self.assertEqual(expected, json.loads(result.stdout))

    def test_csi_manifest_checks_only_installed_native_camera_components(self):
        def entry(name, status="install ok installed"):
            return f"Package: {name}\nStatus: {status}\nVersion: 0.4.0-7\n"
        fixture = "\n".join(entry(name) for name in CSI_PACKAGES)
        fixture += "\n" + entry("unrelated")
        expected = {"schema": 1, "source": "image-dpkg-status",
                    "packages": dict.fromkeys(CSI_PACKAGES, "0.4.0-7")}
        self.assertEqual(expected, csi_inventory(fixture))
        self.assertTrue(set(CSI_PACKAGES).isdisjoint(inventory(fixture)["packages"]))
        incomplete = fixture.replace(entry("libcamera-tools"), entry("libcamera-tools", "deinstall ok config-files"))
        with self.assertRaises(ValueError):
            csi_inventory(incomplete)
        script = Path(__file__).resolve().with_name("image_wifi_packages.py")
        result = subprocess.run([sys.executable, "-I", str(script), "--csi-camera"],
                                input=fixture, text=True, capture_output=True, check=True, timeout=5)
        self.assertEqual(expected, json.loads(result.stdout))

    def test_camera_option_cannot_change_x64_or_forky_images(self):
        script = Path(__file__).resolve().with_name("build_image.sh")
        with TemporaryDirectory() as workdir:
            target = Path(workdir) / "must-not-exist"
            for profile in ("trixie-amd64-test", "forky-arm64-preview"):
                with self.subTest(profile=profile):
                    result = subprocess.run(["bash", str(script), profile, str(target), "--csi-camera"],
                                            text=True, capture_output=True, timeout=3)
                    self.assertEqual(2, result.returncode)
                    self.assertIn("require the Trixie ARM64 profile", result.stderr)
                    self.assertFalse(target.exists())

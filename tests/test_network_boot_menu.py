from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qs, urlsplit

from simpleoffice_network_boot import assets_root, load_boot_settings, render_ipxe_menu, render_ipxe_menu_choice, render_ipxe_usb_script, save_boot_settings


class NetworkBootMenuTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "mini.json"
        self.assets = assets_root(self.config)
        self.assets.mkdir(parents=True)
        for name in ("live.iso", "test-kernel", "test-initrd"):
            (self.assets / name).write_bytes(b"synthetic placeholder")

    def test_selected_firmware_filters_disabled_missing_remote_and_incompatible_entries(self):
        candidates = [
            {"id": "live", "label": "Live ${testvalue}", "mode": "iso", "iso": "live.iso", "architectures": [7, 9]},
            {"id": "ram", "label": "Live RAM", "kernel": "test-kernel", "initrd": "test-initrd", "architectures": [7, 9]},
            {"id": "absent", "mode": "iso", "iso": "absent.iso", "architectures": [9]},
            {"id": "needs-initrd", "kernel": "test-kernel", "initrd": "missing", "architectures": [9]},
            {"id": "disabled", "mode": "iso", "iso": "live.iso", "enabled": False, "architectures": [9]},
            {"id": "other", "mode": "iso", "iso": "live.iso", "architectures": [11]},
            {"id": "remote", "mode": "chain", "chain_url": "https://example.test/boot", "architectures": [9]},
        ]
        save_boot_settings({"enabled": True, "http_base_url": "https://boot.example.test", "profiles": candidates}, self.config)
        menu = render_ipxe_menu("uefi-x64", self.config)
        self.assertIn("choice?profile=live", menu)
        self.assertIn("choice?profile=ram", menu)
        self.assertIn("choose --default local selected", menu)
        self.assertNotIn("--timeout", menu)
        self.assertNotIn("${testvalue}", menu)
        for absent in ("absent", "needs-initrd", "disabled", "other", "remote"):
            self.assertNotIn("choice?profile=" + absent, menu)
        self.assertIn("choice?profile=other", render_ipxe_menu("uefi-arm64", self.config))
        (self.assets / "live.iso").unlink()
        self.assertNotIn("choice?profile=live", render_ipxe_menu("uefi-x64", self.config))

    def test_cached_choice_fails_after_profile_or_required_file_changes(self):
        old = {"id": "test", "mode": "iso", "iso": "live.iso", "architectures": [0]}
        settings = {"enabled": True, "http_base_url": "https://boot.example.test", "profiles": [old]}
        save_boot_settings(settings, self.config)
        menu = render_ipxe_menu("bios", self.config)
        choice_line = next(line for line in menu.splitlines() if "choice?profile=" in line)
        query = parse_qs(urlsplit(choice_line.split()[2]).query)
        revision = query["rev"][0]
        self.assertIn("sanboot https://boot.example.test/network-boot/files/live.iso",
                      render_ipxe_menu_choice("bios", "test", revision, self.config))
        for changed in (
            {**old, "enabled": False},
            {**old, "architectures": [11]},
            {"id": "test", "mode": "chain", "chain_url": "https://example.test/boot", "architectures": [0]},
            {**old, "label": "changed"},
        ):
            save_boot_settings({**settings, "profiles": [changed]}, self.config)
            with self.assertRaises(ValueError):
                render_ipxe_menu_choice("bios", "test", revision, self.config)
        save_boot_settings(settings, self.config)
        (self.assets / "live.iso").unlink()
        with self.assertRaises(ValueError):
            render_ipxe_menu_choice("bios", "test", revision, self.config)

    def test_unknown_architecture_disabled_and_empty_menu(self):
        with self.assertRaises(ValueError):
            render_ipxe_menu("bios", self.config)
        save_boot_settings({"enabled": True, "http_base_url": "https://boot.example.test"}, self.config)
        with self.assertRaises(ValueError):
            render_ipxe_menu("unknown", self.config)
        self.assertIn(":local\nexit\n", render_ipxe_menu("bios", self.config))
        self.assertNotIn("choice?profile=", render_ipxe_menu("bios", self.config))

    def test_usb_script_uses_explicit_base_and_does_not_change_settings(self):
        for base in ("", "http://192.0.2.10:99999", "http://192.0.2.10:0", "http://192.0.2.10?q=1"):
            with self.subTest(base=base):
                save_boot_settings({"http_base_url": base}, self.config)
                with self.assertRaises(ValueError):
                    render_ipxe_usb_script("bios", self.config)
        original = save_boot_settings({"http_base_url": "https://boot.example.test:8443/site"}, self.config)
        script = render_ipxe_usb_script("uefi-x64", self.config)
        self.assertIn("dhcp || goto failed\n", script)
        self.assertIn("https://boot.example.test:8443/site/network-boot/menu?arch=uefi-x64", script)
        self.assertNotIn("kernel ", script)
        with self.assertRaises(ValueError):
            render_ipxe_usb_script("unknown", self.config)
        self.assertEqual(original, load_boot_settings(self.config))


if __name__ == "__main__":
    unittest.main()

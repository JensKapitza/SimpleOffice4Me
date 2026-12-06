import base64
import json
from pathlib import Path
import tempfile
import unittest

from prepare_zero_seed import ED25519_HEADER, prepare


class ZeroSeedTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.key = self.root / "fixture.pub"
        self.key.write_text("ssh-ed25519 " + base64.b64encode(ED25519_HEADER + bytes(range(32))).decode() + " fixture-comment\n")
        self.output = self.root / "seed"

    def test_explicit_one_user_key_only_and_stable_safety_options(self):
        prepare(self.output, "so4me-test", self.key, enable_ssh=True)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o700)
        user_data = self.output / "user-data"
        self.assertEqual(user_data.stat().st_mode & 0o777, 0o600)
        lines = user_data.read_text().splitlines()
        self.assertEqual(lines[0], "#cloud-config")
        self.assertNotIn("fixture-comment", lines[1])
        config = json.loads(lines[1])
        self.assertFalse(config["ssh_pwauth"])
        self.assertTrue(config["disable_root"])
        self.assertTrue(config["users"][0]["lock_passwd"])
        self.assertIn("AllowUsers so4me-test\n", config["write_files"][0]["content"])
        for directive in ("PermitRootLogin no", "PasswordAuthentication no",
                          "KbdInteractiveAuthentication no", "DisableForwarding yes"):
            self.assertIn(directive + "\n", config["write_files"][0]["content"])
        self.assertEqual(config["runcmd"], [["systemctl", "unmask", "ssh.service"],
                                           ["systemctl", "enable", "--now", "ssh.service"]])
        self.assertEqual(len(json.loads((self.output / "meta-data").read_text())["instance-id"].split("-")[-1]), 32)

    def test_no_opt_in_invalid_username_and_marked_up_key_leave_no_output(self):
        with self.assertRaises(ValueError):
            prepare(self.output, "so4me-test", self.key, enable_ssh=False)
        for username in ("root", "debian", "bad\nname", "test;false"):
            with self.subTest(username=username), self.assertRaises(ValueError):
                prepare(self.output, username, self.key, enable_ssh=True)
        self.key.write_text('command="bad" ' + self.key.read_text())
        with self.assertRaises(ValueError):
            prepare(self.output, "so4me-test", self.key, enable_ssh=True)
        self.assertFalse(self.output.exists())

    def test_amd64_profile_is_explicit_and_never_uses_socket_activation(self):
        with self.assertRaises(ValueError):
            prepare(self.output, "so4me-test", self.key, enable_ssh=True, profile="anything-else")
        self.assertFalse(self.output.exists())
        prepare(self.output, "so4me-test", self.key, enable_ssh=True, profile="amd64")
        meta = json.loads((self.output / "meta-data").read_text())
        self.assertEqual(meta["local-hostname"], "simpleoffice-x64")
        self.assertTrue(meta["instance-id"].startswith("simpleoffice-x64-"))
        config = json.loads((self.output / "user-data").read_text().split("\n", 1)[1])
        self.assertFalse(config["ssh_pwauth"])
        self.assertEqual(config["runcmd"][0], ["systemctl", "mask", "--now", "ssh.socket"])
        self.assertEqual(config["runcmd"][-1], ["systemctl", "enable", "--now", "ssh.service"])

    def test_existing_destination_or_symlink_input_preserves_files(self):
        self.output.mkdir()
        (self.output / "user-data").write_text("leave intact")
        with self.assertRaises(FileExistsError):
            prepare(self.output, "so4me-test", self.key, enable_ssh=True)
        self.assertEqual((self.output / "user-data").read_text(), "leave intact")
        alias = self.root / "alias"
        alias.symlink_to(self.key)
        with self.assertRaises(OSError):
            prepare(self.root / "another", "so4me-test", alias, enable_ssh=True)
        self.assertFalse((self.root / "another").exists())

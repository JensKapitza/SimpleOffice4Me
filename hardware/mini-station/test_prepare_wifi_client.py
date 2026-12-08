from configparser import ConfigParser
from pathlib import Path
import errno
import os
import select
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

from prepare_wifi_client import dhcp_network, render, render_networkmanager, write_new


def run_wpa2_terminal(script, target, responses, *options):
    # The child has a tty for getpass but no access to the caller's terminal.
    import pty

    primary, terminal = pty.openpty()
    transcript = bytearray()
    deadline = monotonic() + 8
    try:
        with subprocess.Popen([sys.executable, "-I", str(script), str(target), *options],
                              stdin=terminal, stdout=terminal, stderr=terminal,
                              start_new_session=True) as process:
            os.close(terminal)
            terminal = None
            try:
                for prompt, answer in (*responses, (None, None)):
                    start = len(transcript)
                    while prompt is None or prompt not in transcript[start:]:
                        budget = deadline - monotonic()
                        if budget <= 0 or not select.select([primary], [], [], budget)[0]:
                            raise AssertionError("WPA2 fixture did not finish its terminal dialogue")
                        try:
                            chunk = os.read(primary, 1024)
                        except OSError as error:
                            # Linux PTY master reads raise EIO after its slave closes.
                            if error.errno != errno.EIO:
                                raise
                            chunk = b""
                        if not chunk:
                            if prompt is not None:
                                raise AssertionError("WPA2 fixture closed before its expected prompt")
                            return process.wait(timeout=1), bytes(transcript)
                        transcript.extend(chunk)
                        if len(transcript) > 8192:
                            raise AssertionError("WPA2 fixture exceeded its output budget")
                    os.write(primary, answer + b"\n")
            finally:
                if process.poll() is None:
                    process.kill()
    finally:
        if terminal is not None:
            os.close(terminal)
        os.close(primary)



class WifiClientPreparationTest(unittest.TestCase):
    def test_reference_psk_vector_and_literal_ssid(self):
        rendered = render("IEEE", "password")  # Public reference vector, not a credential.
        self.assertIn("psk=f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e\n", rendered)
        self.assertNotIn("password", rendered)
        hostile = 'K\" } =#'
        self.assertIn("ssid=" + hostile.encode().hex(), render(hostile, "synthetic-only"))
        self.assertNotIn(hostile, render(hostile, "synthetic-only"))
        for ssid, phrase in (("x\n", "password"), ("ä" * 17, "password"), ("", "password"),
                             ("test", "short"), ("test", "password\n"), ("test", "x" * 64)):
            with self.subTest(ssid=ssid, length=len(phrase)), self.assertRaises(ValueError):
                render(ssid, phrase)

    def test_nm_profile_keeps_literal_ssid_and_joins_only_the_local_subnet(self):
        ssid = ' Gärtner ;= # '
        config = ConfigParser(interpolation=None)
        config.read_string(render_networkmanager(ssid, "synthetic-only"))
        decoded = bytes(int(value) for value in config["wifi"]["ssid"].split(";") if value)
        self.assertEqual(ssid.encode("utf-8"), decoded)
        self.assertEqual("wifi", config["connection"]["type"])
        self.assertTrue(config["connection"].getboolean("autoconnect"))
        self.assertNotIn("interface-name", config["connection"])
        self.assertEqual("wpa-psk", config["wifi-security"]["key-mgmt"])
        self.assertEqual("rsn;", config["wifi-security"]["proto"])
        self.assertEqual("1", config["wifi-security"]["wps-method"])
        self.assertRegex(config["wifi-security"]["psk"], r"^[0-9a-f]{64}$")
        self.assertEqual("auto", config["ipv4"]["method"])
        for flag in ("never-default", "ignore-auto-dns", "ignore-auto-routes"):
            self.assertTrue(config["ipv4"].getboolean(flag))
        self.assertFalse(config["ipv4"].getboolean("dhcp-send-hostname"))
        self.assertEqual("disabled", config["ipv6"]["method"])

    @unittest.skipUnless(sys.platform == "linux", "Linux pseudo-terminal needed")
    def test_nm_profile_terminal_keeps_key_private(self):
        script = Path(__file__).with_name("prepare_wifi_client.py").resolve()
        key = b"synthetic-nm-fixture"
        with TemporaryDirectory() as work:
            target = Path(work) / "station.nmconnection"
            status, transcript = run_wpa2_terminal(script, target, (
                (b"Name des Test-WLANs:", b"synthetic-nm-ssid"),
                (b"WPA2-Passphrase (versteckt):", key),
                (b"Passphrase wiederholen:", key),
            ), "--network-manager")
            self.assertEqual(0, status)
            contents = target.read_text()
            self.assertEqual(0o600, target.stat().st_mode & 0o777)
            self.assertNotIn(key, transcript)
            self.assertNotIn(contents.split("psk=")[1].splitlines()[0].encode(), transcript)
            self.assertEqual({target}, set(Path(work).iterdir()))

    def test_private_atomic_write_and_no_overwrite(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            profile = folder / "test.conf"
            payload = render("example", "synthetic-only")
            write_new(profile, payload)
            self.assertEqual(0o600, profile.stat().st_mode & 0o777)
            self.assertEqual(payload, profile.read_text())
            link = folder / "link"
            link.symlink_to(profile)
            for path in (profile, link):
                with self.assertRaises(FileExistsError):
                    write_new(path, "replacement")
            self.assertEqual(payload, profile.read_text())
            self.assertEqual({profile, link}, set(folder.iterdir()))

    def test_dhcp_file_matches_one_wlan_and_ignores_gateway_and_dns(self):
        for value in ("eth0", "wl*", "wl0 wl1", "wl0\nUseRoutes=yes", "wl" + "x" * 14):
            with self.subTest(value=value), self.assertRaises(ValueError):
                dhcp_network(value)
        script = Path(__file__).with_name("prepare_wifi_client.py").resolve()
        with TemporaryDirectory() as work:
            target = Path(work) / "test.network"
            command = [sys.executable, "-I", str(script), str(target), "--dhcp-interface", "wlan0"]
            first = subprocess.run(command, input="", capture_output=True, text=True, timeout=5)
            self.assertEqual(0, first.returncode, first.stderr)
            contents = target.read_text()
            self.assertEqual(dhcp_network("wlan0"), contents)
            self.assertIn("[Match]\nName=wlan0\nType=wlan", contents)
            for setting in ("DHCP=ipv4", "IPv6AcceptRA=no", "UseDNS=no", "UseRoutes=no", "UseGateway=no"):
                self.assertIn(setting + "\n", contents)
            self.assertEqual({target}, set(Path(work).iterdir()))
            second = subprocess.run(command, input="", capture_output=True, text=True, timeout=5)
            self.assertEqual(2, second.returncode)
            self.assertEqual(contents, target.read_text())

    def test_cli_will_not_read_credentials_from_a_pipe(self):
        script = Path(__file__).with_name("prepare_wifi_client.py").resolve()
        with TemporaryDirectory() as work:
            target = Path(work) / "test.conf"
            result = subprocess.run([sys.executable, "-I", str(script), str(target)],
                                    input="synthetic\npassword\n", capture_output=True, text=True, timeout=5)
            self.assertEqual(2, result.returncode)
            self.assertFalse(target.exists())
            self.assertNotIn("password", result.stderr)

    @unittest.skipUnless(sys.platform == "linux", "Linux pseudo-terminal needed")
    def test_terminal_prompts_never_echo_keys_and_mismatch_writes_nothing(self):
        script = Path(__file__).with_name("prepare_wifi_client.py").resolve()
        key, other = b"synthetic-passphrase", b"different-synthetic"
        for confirm, expected in ((key, 0), (other, 2)):
            with self.subTest(exit=expected), TemporaryDirectory() as work:
                target = Path(work) / "test.conf"
                status, transcript = run_wpa2_terminal(script, target, (
                    (b"Name des Test-WLANs:", b"synthetic-ssid"),
                    (b"WPA2-Passphrase (versteckt):", key),
                    (b"Passphrase wiederholen:", confirm),
                ))
                self.assertEqual(expected, status)
                self.assertFalse(key in transcript or other in transcript, "terminal echoed passphrase")
                if expected == 0:
                    contents = render("synthetic-ssid", key.decode("ascii"))
                    self.assertEqual(contents, target.read_text())
                    self.assertFalse(contents.split("psk=")[1].splitlines()[0].encode() in transcript,
                                     "terminal echoed derived key")
                    self.assertEqual(0o600, target.stat().st_mode & 0o777)
                    self.assertEqual({target}, set(Path(work).iterdir()))
                else:
                    self.assertEqual([], list(Path(work).iterdir()))

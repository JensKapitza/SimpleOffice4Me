"""Start the isolated preview through the ordinary SimpleOffice launcher."""
from http.client import HTTPConnection
import hashlib
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tools import intercom_profile, launcher

ROOT = Path(__file__).resolve().parents[1]
NO_OFFICE = """
import sys
from tools import launcher
class RejectOffice:
    def find_spec(self, name, *args):
        if name == 'app' or name.startswith('app.'):
            raise RuntimeError('the profile must not import Office')
sys.meta_path.insert(0, RejectOffice())
launcher.main()
"""


class ProfileSelectionTest(unittest.TestCase):
    def test_existing_start_still_selects_the_full_server(self):
        with patch.object(sys, "argv", ["launcher", "start"]), patch.object(launcher, "start") as full:
            launcher.main()
        full.assert_called_once_with(configure_only=False)

    def test_intercom_selects_early_start_without_office_wizard(self):
        with patch.object(sys, "argv", ["launcher", "start", "--server-profile", "intercom",
                                        "--station-port", "8765"]), patch.object(
            intercom_profile, "serve_station_profile",
        ) as station, patch.object(launcher, "start") as full:
            launcher.main()
        full.assert_not_called()
        station.assert_called_once_with(8765, None)

    def test_operator_config_only_goes_to_intercom_start(self):
        flag = ["--station-config", "/private/floor.toml"]
        with patch.object(sys, "argv", ["launcher", "start", *flag]), patch.object(launcher, "start") as full:
            with patch("sys.stderr"), self.assertRaises(SystemExit) as result:
                launcher.main()
        self.assertEqual(2, result.exception.code)
        full.assert_not_called()
        with patch.object(sys, "argv", ["launcher", "start", "--server-profile", "intercom", *flag]), patch.object(
            intercom_profile, "serve_station_profile",
        ) as station:
            launcher.main()
        station.assert_called_once_with(8080, "/private/floor.toml")

    def test_station_cannot_restart_existing_office_or_use_invalid_port(self):
        with patch.object(sys, "argv", ["launcher", "restart", "--server-profile", "intercom"]), patch(
            "tools.service_control.stop",
        ) as stop, patch("sys.stderr"):
            with self.assertRaises(SystemExit) as result:
                launcher.main()
        self.assertEqual(2, result.exception.code)
        stop.assert_not_called()
        for value in (0, 80, 65536, True):
            with self.subTest(port=value), self.assertRaises(ValueError):
                intercom_profile.station_port(value)


def free_endpoint():
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        return reserve.getsockname()


def floor_fixture(root, address, port):
    with patch.object(sys, "path", [str(ROOT / "examples" / "intercom"), *sys.path]):
        from loopback_test_credentials import EndpointFixtures

    rooms = root / "floor-state"
    rooms.mkdir(mode=0o700)
    endpoint = EndpointFixtures(root)
    cert, key = endpoint.pairs["floor"]
    door_cert = endpoint.pairs["door"][0]
    config = root / "private-floor.toml"
    fields = {
        "bind": address, "port": port, "ca": endpoint.ca.name, "cert": cert.name, "key": key.name,
        "state-dir": rooms.name, "installation": "house", "floor": "floor", "door": "door",
        "door-fingerprint": hashlib.sha256(ssl.PEM_cert_to_DER_cert(door_cert.read_text())).hexdigest(),
        "input": "ring",
    }
    config.write_text("\n".join(f"{key} = {json.dumps(value)}" for key, value in fields.items())
                      + "\nwithout-audio = true\n", encoding="utf-8")
    config.chmod(0o600)
    return endpoint, config, rooms


def request_ring(test, endpoint, address, port):
    with patch.object(sys, "path", [str(ROOT / "examples" / "intercom"), *sys.path]):
        from device_event_codec import encode_press

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            connection = socket.create_connection((address, port), timeout=1)
            break
        except ConnectionRefusedError:
            time.sleep(0.05)
    else:
        test.fail("real receiver did not listen")
    with connection, endpoint.context("door", False).wrap_socket(connection) as channel:
        test.assertTrue(endpoint.authenticates(channel, "floor"))
        channel.sendall(encode_press(1, "ring"))
        with channel.makefile("rb") as stream:
            test.assertRegex(stream.readline(96), rb"^SO1-ACK 1 [0-9a-f]{32}\n$")


LINUX_RECEIVER = sys.platform == "linux" and os.getuid() != 0


@unittest.skipUnless(LINUX_RECEIVER, "unprivileged Linux only")
class LocalReceiverTest(unittest.TestCase):
    def test_operator_config_starts_real_tls_receiver_and_exit_closes_it(self):
        with tempfile.TemporaryDirectory() as work:
            address, port = free_endpoint()
            endpoint, config, rooms = floor_fixture(Path(work), address, port)
            config.chmod(0o644)
            with self.assertRaises(ValueError), intercom_profile.local_receiver(intercom_profile.receiver_command(config)):
                self.fail("unprotected configuration must not start")
            self.assertEqual([], list(rooms.iterdir()))
            config.chmod(0o600)
            with intercom_profile.local_receiver(intercom_profile.receiver_command(config)):
                request_ring(self, endpoint, address, port)
            with self.assertRaises(ConnectionRefusedError):
                socket.create_connection((address, port), timeout=1)


class LoopbackProfileTest(unittest.TestCase):
    def test_http_profile_never_imports_office_and_has_no_office_endpoints(self):
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]

        def get(path, host=None, method="GET"):
            connection = HTTPConnection("127.0.0.1", port, timeout=1)
            try:
                connection.request(method, path, headers={"Host": host} if host else {})
                reply = connection.getresponse()
                return reply.status, reply.getheader("Cache-Control"), reply.read()
            finally:
                connection.close()

        command = [sys.executable, "-c", NO_OFFICE, "start", "--server-profile", "intercom",
                   "--station-port", str(port)]
        with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
            try:
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        self.fail(process.stderr.read().decode())
                    try:
                        status, cache, body = get("/")
                        break
                    except OSError:
                        time.sleep(0.05)
                else:
                    self.fail("station preview did not open its loopback port")
                self.assertEqual((200, "no-store"), (status, cache))
                self.assertIn(b"<h1>Klingelstation</h1>", body)
                for path in ("/documents", "/library", "/federation", "/admin", "/work", "/finance", "/caldav"):
                    with self.subTest(path=path):
                        self.assertEqual(404, get(path)[0])
                self.assertEqual(405, get("/", method="POST")[0])
                self.assertEqual(400, get("/", host=f"unrelated.example:{port}")[0])
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=5)


    @unittest.skipUnless(LINUX_RECEIVER, "unprivileged Linux only")
    def test_one_launcher_serves_http_and_tls_until_sigterm(self):
        # Get distinct, ephemeral ports while both reservations are held.
        with tempfile.TemporaryDirectory() as work, socket.socket() as http, socket.socket() as floor:
            http.bind(("127.0.0.1", 0))
            floor.bind(("127.0.0.1", 0))
            address, http_port = http.getsockname()
            _, floor_port = floor.getsockname()
            endpoint, config, _ = floor_fixture(Path(work), address, floor_port)
            http.close()
            floor.close()
            command = [sys.executable, "-c", NO_OFFICE, "start", "--server-profile", "intercom",
                       "--station-port", str(http_port), "--station-config", str(config)]
            with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
                try:
                    request_ring(self, endpoint, address, floor_port)
                    with self.subTest("HTTP while the receiver is available"):
                        connection = HTTPConnection(address, http_port, timeout=3)
                        try:
                            connection.request("GET", "/")
                            reply = connection.getresponse()
                            self.assertEqual((200, "no-store"), (reply.status, reply.getheader("Cache-Control")))
                            self.assertIn(b"<h1>Klingelstation</h1>", reply.read())
                            connection.request("GET", "/finance")
                            self.assertEqual(404, connection.getresponse().status)
                        finally:
                            connection.close()
                finally:
                    if process.poll() is None:
                        process.terminate()
                    try:
                        _, errors = process.communicate(timeout=12)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate(timeout=3)
                        raise
                self.assertEqual(0, process.returncode, errors.decode())
            for port in (http_port, floor_port):
                with self.subTest(port=port), self.assertRaises(ConnectionRefusedError):
                    socket.create_connection((address, port), timeout=1)

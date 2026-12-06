"""Start the isolated preview through the ordinary SimpleOffice launcher."""
from http.client import HTTPConnection
import hashlib
import json
import os
import shutil
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch
import wave
from zipfile import ZipFile

from tools import intercom_profile, launcher

ROOT = Path(__file__).resolve().parents[1]
FLOOR_RUNTIME_FILES = frozenset({
    "alsa_chime.py", "device_event_codec.py", "floor_access.py", "floor_display_pipe.py",
    "ring_ledger.py", "ring_snapshot.py", "run_station.py", "standalone_chime.py",
    "station_config_file.py", "station_receiver.py",
})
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
    def test_floor_receiver_source_manifest_is_explicit(self):
        prefix = "include examples/intercom/"
        manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        directives = {line.removeprefix(prefix) for line in manifest.splitlines() if line.startswith(prefix)}
        self.assertEqual(FLOOR_RUNTIME_FILES, directives)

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


def delayed_receiver_fixture(case):
    """Simulate only the temporary missing interface; leave TLS and socket IO real."""
    witness, release, wrapper = (case / name for name in ("address-waiting", "address-ready", "receiver-fixture.py"))
    wrapper.write_text("""
import errno
from pathlib import Path
import sys

runner = Path(sys.argv.pop(1))
waiting = Path(sys.argv.pop(1))
release = Path(sys.argv.pop(1))
sys.path.insert(0, str(runner.parent))
import run_station

normal_listener = run_station.open_listener

def wait_for_address(address, port):
    if not release.is_file():
        waiting.touch()
        raise OSError(errno.EADDRNOTAVAIL, "simulated address not available")
    return normal_listener(address, port)

run_station.open_listener = wait_for_address
sys.exit(run_station.main())
""")
    return wrapper, witness, release


def expect_console_status(test, address, port, process, expected, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and process.poll() is None:
        connection = HTTPConnection(address, port, timeout=1)
        try:
            connection.request("GET", "/")
            reply = connection.getresponse()
            body = reply.read()
            test.assertEqual((200, "no-store"), (reply.status, reply.getheader("Cache-Control")))
            if expected in body:
                return
        except ConnectionRefusedError:
            pass
        finally:
            connection.close()
        time.sleep(0.05)
    test.fail("station console did not show the expected receiver status")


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


def virtual_chime_fixture(root, station_config, env):
    """Use a real Debian aplay with a private file PCM, never a host audio device."""
    audio = root / "virtual-chime.raw"
    wav = root / "chime.wav"
    samples = bytes.fromhex("002000e0") * 1800
    with wave.open(str(wav), "wb") as target:
        target.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        target.writeframes(samples)
    alsa = root / "alsa-fixture.conf"
    alsa.write_text(
        "pcm.null { type null }\n"
        "pcm.plughw {\n"
        "    @args [ CARD DEV ]\n"
        "    @args.CARD { type string }\n"
        "    @args.DEV { type integer }\n"
        "    type file\n"
        '    slave.pcm "null"\n'
        f"    file {json.dumps(str(audio))}\n"
        '    format "raw"\n'
        "}\n", encoding="utf-8",
    )
    text = station_config.read_text(encoding="utf-8").replace(
        "without-audio = true\n", 'pcm = "plughw:CARD=VIRTUAL,DEV=0"\nwav = "chime.wav"\n',
    )
    station_config.write_text(text, encoding="utf-8")
    env["ALSA_CONFIG_PATH"] = str(alsa)
    return audio, samples


def expect_virtual_chime(test, audio, samples):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if audio.is_file() and audio.stat().st_size >= len(samples):
            with audio.open("rb") as stream:
                test.assertEqual(samples, stream.read(len(samples)))
            return
        time.sleep(0.05)
    test.fail("Real aplay did not write the synthetic chime into the isolated virtual ALSA device")


def install_local_test_wheel(root, wheel):
    target = root / "installed"
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-deps", "--no-index",
                    "--target", str(target), str(wheel)], cwd=root, check=True, capture_output=True, timeout=30)
    return target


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
            ready = Event()
            with intercom_profile.local_receiver(intercom_profile.receiver_command(config), capture_status=True) as worker:
                request_ring(self, endpoint, address, port)
                buffer = bytearray()
                deadline = time.monotonic() + 2
                while not ready.is_set() and time.monotonic() < deadline:
                    intercom_profile.watch_readiness(worker.stdout, ready, buffer)
                    time.sleep(0.01)
                self.assertTrue(ready.is_set(), "real receiver did not report readiness")
            with self.assertRaises(ConnectionRefusedError):
                socket.create_connection((address, port), timeout=1)


    def test_receiver_port_collision_stops_profile_supervision(self):
        with tempfile.TemporaryDirectory() as work, socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            _, config, rooms = floor_fixture(Path(work), *busy.getsockname())
            script = """
import sys
from threading import Event
import time
from tools import intercom_profile as profile
class WaitingConsole:
    def run(self):
        while True:
            time.sleep(0.05)
with profile.local_receiver(profile.receiver_command(sys.argv[1])) as worker:
    profile.run_with_receiver(WaitingConsole(), worker)
"""
            result = subprocess.run([sys.executable, "-c", script, str(config)], cwd=ROOT, capture_output=True,
                                    text=True, timeout=5)
            self.assertEqual(1, result.returncode, result.stderr)
            self.assertIn("Klingelempfänger wurde beendet", result.stderr)
            self.assertEqual([], list(rooms.iterdir()))

    @unittest.skipUnless(os.environ.get("SO4ME_INTERCOM_TEST_WHEEL"), "no built wheel supplied")
    def test_installed_wheel_starts_receiver_outside_checkout_without_test_files(self):
        wheel = Path(os.environ["SO4ME_INTERCOM_TEST_WHEEL"]).resolve()
        prefix = "tools/_intercom_runtime/"
        with ZipFile(wheel) as archive:
            runtime_files = {name.removeprefix(prefix) for name in archive.namelist() if name.startswith(prefix)}
            self.assertEqual(FLOOR_RUNTIME_FILES, runtime_files)
            for name in runtime_files:
                self.assertEqual((ROOT / "examples" / "intercom" / name).read_bytes(), archive.read(prefix + name))
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            target = install_local_test_wheel(root, wheel)
            address, port = free_endpoint()
            endpoint, config, _ = floor_fixture(root, address, port)
            script = """
import sys
from pathlib import Path
from tools import intercom_profile as profile
command = profile.receiver_command(sys.argv[1])
expected = Path(sys.argv[2]) / "tools" / "_intercom_runtime" / "run_station.py"
assert Path(command[2]) == expected
# Import both display modules from the installed receiver, not the checkout.
sys.path.insert(0, str(expected.parent))
import floor_display_pipe
import ring_snapshot
assert Path(floor_display_pipe.__file__).resolve() == expected.with_name("floor_display_pipe.py").resolve()
assert Path(ring_snapshot.__file__).resolve() == expected.with_name("ring_snapshot.py").resolve()
with profile.local_receiver(command):
    assert input() == "stop"
"""
            env = {**os.environ, "PYTHONPATH": str(target), "PYTHONNOUSERSITE": "1"}
            with subprocess.Popen([sys.executable, "-c", script, str(config), str(target)], cwd=root, env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as runner:
                try:
                    request_ring(self, endpoint, address, port)
                finally:
                    _, errors = runner.communicate(b"stop\n", timeout=12)
                self.assertEqual(0, runner.returncode, errors.decode())
            with self.assertRaises(ConnectionRefusedError):
                socket.create_connection((address, port), timeout=1)


class SystemStationUnitTest(unittest.TestCase):
    def test_intercom_unit_is_login_independent_and_has_isolated_writes(self):
        unit = (ROOT / "packaging" / "simpleoffice-intercom.service").read_text()
        expected = "/opt/simpleoffice-intercom/venv/bin/python -I -m tools.launcher start --server-profile intercom"
        self.assertIn(f"ExecStart={expected} --station-config /etc/simpleoffice-intercom/floor.toml\n", unit)
        for setting in (
            "User=simpleoffice-intercom", "Group=simpleoffice-intercom", "WantedBy=multi-user.target",
            "StateDirectory=simpleoffice-intercom", "StateDirectoryMode=0700", "UMask=0077",
            "ProtectSystem=strict", "ProtectHome=yes", "NoNewPrivileges=yes", "KillMode=mixed",
        ):
            self.assertIn(setting + "\n", unit)
        self.assertNotIn("ReadWritePaths", unit)
        self.assertNotIn("SupplementaryGroups", unit)
        self.assertNotIn("network-online.target", unit)

    @unittest.skipUnless(shutil.which("systemd-analyze"), "systemd verifier unavailable")
    def test_systemd_verifies_intercom_unit_without_installing_it(self):
        unit = ROOT / "packaging" / "simpleoffice-intercom.service"
        with tempfile.TemporaryDirectory() as work:
            preview = Path(work) / unit.name
            # Only replace the production interpreter path for static verification.
            preview.write_text(unit.read_text().replace("/opt/simpleoffice-intercom/venv/bin/python", "/usr/bin/python3"))
            drop_in = preview.with_suffix(".service.d")
            drop_in.mkdir()
            example = ROOT / "packaging" / "simpleoffice-intercom-display.conf.example"
            content = example.read_text()
            self.assertIn("\nExecStart=\nExecStart=", content)
            self.assertIn("--station-config /etc/simpleoffice-intercom/floor.toml", content)
            self.assertIn("--station-display-key /etc/simpleoffice-intercom/floor-display.key", content)
            self.assertNotIn("--station-display-key", preview.read_text())
            (drop_in / "10-floor-display.conf").write_text(content.replace(
                "/opt/simpleoffice-intercom/venv/bin/python", "/usr/bin/python3"))
            # A sandbox without /run/systemd can still check syntax in user scope.
            scope = [] if Path("/run/systemd").is_dir() else ["--user"]
            result = subprocess.run(["systemd-analyze", *scope, "verify", str(preview)],
                                    env={**os.environ, "XDG_RUNTIME_DIR": work},
                                    capture_output=True, text=True, timeout=10)
        self.assertEqual(0, result.returncode, result.stderr)


@unittest.skipUnless(sys.platform == "linux", "Linux receiver only")
class ReceiverReadinessTest(unittest.TestCase):
    def test_partial_child_status_and_no_false_readiness_after_noise(self):
        for first, expected in ((b"Station ", True), (b"Wrong prefix", False)):
            with self.subTest(first=first):
                reader, writer = os.pipe()
                with os.fdopen(reader, "rb") as stream, os.fdopen(writer, "wb", buffering=0) as source:
                    state, buffer = Event(), bytearray()
                    self.assertIs(stream, intercom_profile.watch_readiness(stream, state, buffer))
                    with patch("builtins.print"):
                        source.write(first)
                        intercom_profile.watch_readiness(stream, state, buffer)
                        self.assertFalse(state.is_set())
                        source.write(b"bereit.\n" if expected else b"Station bereit.\n")
                        intercom_profile.watch_readiness(stream, state, buffer)
                        self.assertEqual(expected, state.is_set())

    def test_configured_console_distinguishes_waiting_from_ready(self):
        ready = Event()
        app = intercom_profile.create_app(8765, ready.is_set)
        with app.test_client() as client:
            response = client.get("/", base_url="http://127.0.0.1:8765")
            self.assertIn(b"wartet auf die lokale Adresse", response.data)
            self.assertNotIn(b"Rufempf\xc3\xa4nger bereit.", response.data)
            ready.set()
            response = client.get("/", base_url="http://127.0.0.1:8765")
            self.assertIn(b"Rufempf\xc3\xa4nger bereit.", response.data)
            self.assertNotIn(b"wartet auf die lokale Adresse", response.data)
            self.assertEqual("no-store", response.headers["Cache-Control"])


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
                self.assertIn(b"Vorschau ohne Rufempf\xc3\xa4nger.", body)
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
        self.check_combined_launcher(ROOT)

    @unittest.skipUnless(LINUX_RECEIVER and os.environ.get("SO4ME_INTERCOM_TEST_WHEEL"),
                         "built wheel on unprivileged Linux required")
    def test_installed_launcher_serves_http_and_tls_outside_checkout(self):
        wheel = Path(os.environ["SO4ME_INTERCOM_TEST_WHEEL"]).resolve()
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            self.check_combined_launcher(root, install_local_test_wheel(root, wheel),
                                         verify_alsa=os.environ.get("SO4ME_INTERCOM_TEST_REAL_APLAY") == "1")

    def check_combined_launcher(self, cwd, installed=None, *, verify_alsa=False):
        script = NO_OFFICE
        env = None
        if installed is not None:
            script = NO_OFFICE.replace("launcher.main()", """
from pathlib import Path
assert Path(launcher.__file__).resolve().is_relative_to(Path(sys.argv.pop(1)))
launcher.main()
""")
            env = {**os.environ, "PYTHONPATH": str(installed), "PYTHONNOUSERSITE": "1"}
        # Get distinct, ephemeral ports while both reservations are held.
        with tempfile.TemporaryDirectory() as work, socket.socket() as http, socket.socket() as floor:
            http.bind(("127.0.0.1", 0))
            floor.bind(("127.0.0.1", 0))
            address, http_port = http.getsockname()
            _, floor_port = floor.getsockname()
            endpoint, config, _ = floor_fixture(Path(work), address, floor_port)
            chime = virtual_chime_fixture(Path(work), config, env) if verify_alsa else None
            http.close()
            floor.close()
            command = [sys.executable, "-c", script]
            if installed is not None:
                command.append(str(installed))
            command += ["start", "--server-profile", "intercom", "--station-port", str(http_port),
                        "--station-config", str(config)]
            with subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.PIPE) as process:
                try:
                    request_ring(self, endpoint, address, floor_port)
                    if chime is not None:
                        expect_virtual_chime(self, *chime)
                    with self.subTest("HTTP while the receiver is available"):
                        connection = HTTPConnection(address, http_port, timeout=3)
                        try:
                            deadline = time.monotonic() + 3
                            while time.monotonic() < deadline:
                                connection.request("GET", "/")
                                reply = connection.getresponse()
                                self.assertEqual((200, "no-store"), (reply.status, reply.getheader("Cache-Control")))
                                body = reply.read()
                                if b"Rufempf\xc3\xa4nger bereit." in body:
                                    break
                                time.sleep(0.05)
                            else:
                                self.fail("console did not receive the availability signal from the TLS receiver")
                            self.assertIn(b"<h1>Klingelstation</h1>", body)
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


    @unittest.skipUnless(LINUX_RECEIVER, "unprivileged Linux only")
    def test_one_launcher_waits_for_configured_address_then_accepts_fresh_ring(self):
        startup = NO_OFFICE.replace("launcher.main()", """
from tools import intercom_profile
fixture = sys.argv[1:4]
del sys.argv[1:4]
original = intercom_profile.receiver_command
def defer(config):
    python, flag, runner, *args = original(config)
    wrapper, waiting, release = fixture
    return [python, flag, wrapper, runner, waiting, release, *args]
intercom_profile.receiver_command = defer
launcher.main()
""")
        with tempfile.TemporaryDirectory() as work, socket.socket() as http, socket.socket() as floor:
            root = Path(work)
            wrapper, waiting, release = delayed_receiver_fixture(root)
            http.bind(("127.0.0.1", 0))
            floor.bind(("127.0.0.1", 0))
            address, http_port = http.getsockname()
            _, floor_port = floor.getsockname()
            endpoint, config, rooms = floor_fixture(root, address, floor_port)
            http.close()
            floor.close()
            command = [sys.executable, "-c", startup, str(wrapper), str(waiting), str(release),
                       "start", "--server-profile", "intercom", "--station-port", str(http_port),
                       "--station-config", str(config)]
            with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
                try:
                    deadline = time.monotonic() + 8
                    while not waiting.is_file() and time.monotonic() < deadline and process.poll() is None:
                        time.sleep(0.05)
                    self.assertTrue(waiting.is_file(), "fixture did not reach EADDRNOTAVAIL")
                    expect_console_status(self, address, http_port, process, b"wartet auf die lokale Adresse")
                    with self.assertRaises(ConnectionRefusedError):
                        socket.create_connection((address, floor_port), timeout=1)
                    self.assertEqual([], list(rooms.iterdir()))
                    release.touch()
                    expect_console_status(self, address, http_port, process, "Rufempfänger bereit.".encode())
                    request_ring(self, endpoint, address, floor_port)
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


    @unittest.skipUnless(LINUX_RECEIVER, "unprivileged Linux only")
    def test_one_launcher_shuts_http_if_the_configured_receiver_cannot_bind(self):
        with tempfile.TemporaryDirectory() as work, socket.socket() as busy:
            busy.bind(("127.0.0.1", 0))
            busy.listen(1)
            _, config, rooms = floor_fixture(Path(work), *busy.getsockname())
            address, http_port = free_endpoint()
            command = [sys.executable, "-c", NO_OFFICE, "start", "--server-profile", "intercom",
                       "--station-port", str(http_port), "--station-config", str(config)]
            stopped = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=8)
            self.assertEqual(1, stopped.returncode, stopped.stderr)
            self.assertIn("Klingelempfänger wurde beendet", stopped.stderr)
            self.assertEqual([], list(rooms.iterdir()))
            with self.assertRaises(ConnectionRefusedError):
                socket.create_connection((address, http_port), timeout=1)


@unittest.skipUnless(LINUX_RECEIVER, "unprivileged Linux only")
class PrivateDisplayTest(unittest.TestCase):
    # Public mock data, used only by the loopback subprocess in these tests.
    DISPLAY_FIXTURE_VALUE = "public-intercom-test-fixture-not-a-production-credential"

    @classmethod
    def _display_fixture_file(cls, root):
        # Create it privately from the start; never write a production credential here.
        with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", dir=root, prefix="display-key-",
                                         delete=False) as fixture:
            fixture.write(cls.DISPLAY_FIXTURE_VALUE)
            return Path(fixture.name)

    def test_paired_door_image_reaches_only_authenticated_floor_display(self):
        from base64 import b64encode
        from io import BytesIO

        from PIL import Image

        with patch.object(sys, "path", [str(ROOT / "examples" / "intercom"), *sys.path]):
            from device_event_codec import decode_ack, encode_press
            from ring_snapshot import send_snapshot
            from send_door_ring import fingerprint

        with tempfile.TemporaryDirectory() as work, socket.socket() as http, socket.socket() as ring, socket.socket() as media:
            root = Path(work)
            for listener in (http, ring, media):
                listener.bind(("127.0.0.1", 0))
            address, port = http.getsockname()
            floor_port, img_port = ring.getsockname()[1], media.getsockname()[1]
            endpoint, config, rooms = floor_fixture(root, address, floor_port)
            with config.open("a", encoding="utf-8") as settings:
                settings.write(f"snapshot-port = {img_port}\n")
            display_fixture = self.DISPLAY_FIXTURE_VALUE
            view_key = self._display_fixture_file(root)
            self.assertEqual(0o600, view_key.stat().st_mode & 0o777)
            http.close()
            ring.close()
            media.close()
            command = [sys.executable, "-c", NO_OFFICE, "start", "--server-profile", "intercom",
                       "--station-port", str(port), "--station-config", str(config),
                       "--station-display-key", str(view_key)]
            with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
                try:
                    expect_console_status(self, address, port, process, b"Rufempf\xc3\xa4nger bereit.")

                    def get(path, key=None, **extra):
                        connection = HTTPConnection(address, port, timeout=3)
                        headers = dict(extra)
                        if key is not None:
                            headers["Authorization"] = "Basic " + b64encode(f"etage:{key}".encode()).decode()
                        try:
                            connection.request("GET", path, headers=headers)
                            response = connection.getresponse()
                            return response.status, dict(response.getheaders()), response.read()
                        finally:
                            connection.close()

                    self.assertNotIn(b"/etage/bild", get("/")[2])
                    self.assertEqual(401, get("/etage/bild")[0])
                    self.assertEqual(401, get("/etage/bild", "another-floor")[0])
                    self.assertEqual(204, get("/etage/bild", display_fixture)[0])
                    client = endpoint.context("door", False)
                    client.check_hostname = True

                    def press(counter):
                        with socket.create_connection((address, floor_port), timeout=2) as raw:
                            with client.wrap_socket(raw, server_hostname="floor") as channel:
                                channel.sendall(encode_press(counter, "ring"))
                                with channel.makefile("rb") as stream:
                                    return decode_ack(stream.readline(96), counter)

                    event = press(1)
                    jpeg = BytesIO()
                    Image.new("RGB", (160, 120), (180, 51, 34)).save(jpeg, format="JPEG")
                    self.assertTrue(send_snapshot((address, img_port), client, "floor",
                                                  fingerprint(endpoint.pairs["floor"][0]), event, jpeg.getvalue()))
                    self.assertEqual(401, get("/etage/bild")[0])
                    self.assertEqual(404, get("/etage/bild", display_fixture, **{"Sec-Fetch-Site": "cross-site"})[0])
                    status, headers, body = get("/etage/bild", display_fixture)
                    self.assertEqual((200, "no-store", "image/jpeg"),
                                     (status, headers["Cache-Control"], headers["Content-Type"]))
                    self.assertTrue(0 < int(headers["X-Intercom-View-Millis"]) <= 2000)
                    with Image.open(BytesIO(body)) as frame:
                        frame.load()
                        self.assertEqual((160, 120), frame.size)
                    self.assertNotIn(display_fixture.encode(), get("/etage", display_fixture)[2])

                    chromium = os.environ.get("SO4ME_INTERCOM_TEST_CHROMIUM")
                    if chromium:
                        from playwright.sync_api import expect, sync_playwright
                        with sync_playwright() as pw:
                            browser = pw.chromium.launch(executable_path=None if chromium == "playwright" else chromium)
                            context = browser.new_context(http_credentials={"username": "etage", "password": display_fixture})
                            page = context.new_page()
                            try:
                                page.goto(f"http://{address}:{port}/etage", timeout=7000)
                                frame = page.locator("#frame")
                                # Match the DOM property without string evaluation under the station's CSP.
                                expect(frame).to_have_js_property("naturalWidth", 160, timeout=7000)
                                context.set_offline(True)
                                page.locator("#frame").wait_for(state="hidden", timeout=5000)
                                context.set_offline(False)
                                expect(frame).to_have_js_property("naturalWidth", 160, timeout=7000)
                                press(2)
                                page.locator("#frame").wait_for(state="hidden", timeout=5000)
                            finally:
                                browser.close()
                    else:
                        press(2)
                    self.assertEqual(204, get("/etage/bild", display_fixture)[0])
                    self.assertTrue(all(path.name.startswith("ring-ledger.sqlite3") for path in rooms.iterdir()))
                finally:
                    if process.poll() is None:
                        process.terminate()
                    _, errors = process.communicate(timeout=10)
                self.assertEqual(0, process.returncode, errors.decode())

    def test_insecure_display_key_never_blocks_a_cold_ring(self):

        with tempfile.TemporaryDirectory() as work, socket.socket() as http, socket.socket() as ring:
            root = Path(work)
            http.bind(("127.0.0.1", 0))
            ring.bind(("127.0.0.1", 0))
            address, port = http.getsockname()
            floor_port = ring.getsockname()[1]
            endpoint, config, _ = floor_fixture(root, address, floor_port)
            key = self._display_fixture_file(root)
            key.chmod(0o644)
            http.close()
            ring.close()
            command = [sys.executable, "-c", NO_OFFICE, "start", "--server-profile", "intercom",
                       "--station-port", str(port), "--station-config", str(config),
                       "--station-display-key", str(key)]
            with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as process:
                try:
                    expect_console_status(self, address, port, process, b"Rufempf\xc3\xa4nger bereit.")
                    request_ring(self, endpoint, address, floor_port)
                    connection = HTTPConnection(address, port, timeout=2)
                    try:
                        connection.request("GET", "/etage")
                        self.assertEqual(404, connection.getresponse().status)
                    finally:
                        connection.close()
                finally:
                    if process.poll() is None:
                        process.terminate()
                    _, errors = process.communicate(timeout=10)
                self.assertEqual(0, process.returncode, errors.decode())
                self.assertIn(b"Etagenbild nicht freigeschaltet", errors)
                self.assertNotIn(key.read_bytes(), errors)


class DisplayScriptTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js required for display script regression")
    def test_display_rejects_stale_frames(self):
        from tools.intercom_display import _SCRIPT

        result = subprocess.run(
            ["node", str(ROOT / "tests" / "test_intercom_display_script.cjs")],
            input=_SCRIPT, capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

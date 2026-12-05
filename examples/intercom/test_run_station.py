"""Start the real standalone entry point with temporary TLS and no hardware."""
from argparse import Namespace
from contextlib import closing, redirect_stderr
import errno
import io
import hashlib
import json
from pathlib import Path
import select
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch, Mock

from device_event_codec import DeviceOutbox, decode_ack, encode_press
from door_gpio import poll, validate_line, watch
from run_station import open_listener, report_certificate_time, serve, wait_for_listener
from loopback_test_credentials import EndpointFixtures


class SampleClock:
    def __init__(self, milliseconds):
        self.ms = milliseconds
        self.index = 0

    def now(self):
        return self.ms[self.index] / 1000

    def is_set(self):
        return self.index == len(self.ms)

    def wait(self, _):
        self.index += 1


class DoorGpioTest(unittest.TestCase):
    def assert_rings(self, samples, expected):
        clock = SampleClock([ms for ms, _ in samples])
        rings = []
        poll(lambda: samples[clock.index][1], lambda: rings.append(clock.ms[clock.index]), clock, clock.now)
        self.assertEqual(expected, rings)

    def test_press_at_boot_bounce_repeat_and_stable_release(self):
        self.assert_rings([
            (0, True), (50, True), (90, True), (100, False), (125, False), (150, False),
            (160, True), (170, False), (175, True), (201, True), (220, True),
            (250, True), (280, False), (300, True), (340, True), (360, False),
            (390, False), (405, False), (420, True), (450, True), (465, True),
        ], [220, 465])

    def test_polling_pause_disarms_even_when_pressed_since_last_sample(self):
        self.assert_rings([
            (0, False), (50, False), (60, True), (200, True), (250, True),
            (260, False), (310, False), (320, True), (370, True),
        ], [370])

    def test_optional_driver_uses_exclusive_active_low_input_and_releases_it(self):
        from contextlib import contextmanager

        gpiod, line, inputs = Mock(), Mock(), Mock()
        opened = []

        @contextmanager
        def request(*args, **kwargs):
            opened.append((args, kwargs))
            try:
                yield inputs
            finally:
                opened.append("released")

        gpiod.request_lines = request
        clock = SampleClock([0, 50, 60, 110, 150])
        inputs.get_value.side_effect = lambda _: line.Value.ACTIVE if clock.index >= 2 else line.Value.INACTIVE
        ring = Mock()
        with patch("door_gpio.import_module", side_effect=[gpiod, line]), patch(
            "door_gpio.poll", side_effect=lambda read, send, stop: poll(read, send, stop, clock.now),
        ), patch("builtins.print"):
            watch("/dev/gpiochip0", 17, ring, clock)
        gpiod.LineSettings.assert_called_once_with(direction=line.Direction.INPUT, bias=line.Bias.PULL_UP,
                                                   active_low=True)
        self.assertEqual(opened, [(("/dev/gpiochip0",), {"consumer": "simpleoffice-intercom-door",
                          "config": {17: gpiod.LineSettings.return_value}}), "released"])
        ring.assert_called_once_with()

    def test_silent_resolution_requires_matching_reply_kind_and_counter(self):
        old = encode_press(4, "ring")
        replace = Mock()
        outbox = DeviceOutbox(lambda: old, replace)
        for reply in (b"SO1-SYNCED 5 missed\n", b"SO1-SYNCED 4 unknown\n", b"SO1-SYNCED 4 accepted",
                      b"SO1-ACK 4 0123456789abcdef0123456789abcdef\n"):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                outbox.reconcile(reply)
        replace.assert_not_called()
        self.assertEqual("missed", outbox.reconcile(b"SO1-SYNCED 4 missed\n"))
        replace.assert_called_once_with(b"SO1-IDLE 5 -\n")

    def test_reject_invalid_chip_and_offset(self):
        validate_line("/dev/gpiochip0", 17)
        for args in ((None, 17), ("/dev/null", 17), ("/dev/gpiochip0/other", 17),
                     ("/dev/gpiochip0", -1), ("/dev/gpiochip0", True)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                validate_line(*args)


class ClockDiagnosticTest(unittest.TestCase):
    @staticmethod
    def failure(code):
        error = ssl.SSLCertVerificationError(1, "test-fixture-private-data")
        error.verify_code = code
        return error

    def test_expiry_codes_come_from_real_openssl_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            fixtures = EndpointFixtures(Path(temp))
            now = int(time.time())
            cert, _ = fixtures.pairs["floor"]
            for delta, code, hint in ((-172800, 9, "noch nicht gültig"),
                                      (172800, 10, "abgelaufen")):
                args = ["openssl", "verify", "-CAfile", fixtures.ca, "-attime", str(now + delta), cert]
                result = subprocess.run(args, capture_output=True, timeout=10)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"error {code} at ".encode(), result.stderr)
                output = io.StringIO()
                with redirect_stderr(output):
                    self.assertTrue(report_certificate_time(self.failure(code)))
                    self.assertFalse(report_certificate_time(self.failure(62)))
                self.assertIn(hint, output.getvalue())
                self.assertIn("Uhrzeit", output.getvalue())
                self.assertNotIn("test-fixture-private-data", output.getvalue())
            self.assertEqual(0, subprocess.run(
                ["openssl", "verify", "-CAfile", fixtures.ca, cert], capture_output=True, timeout=10,
            ).returncode)

    def test_floor_rate_limits_failed_handshakes_and_does_not_invoke_receiver(self):
        from unittest.mock import MagicMock
        listener, conn, context, receiver = Mock(), MagicMock(), Mock(), Mock()
        listener.accept.return_value = (conn, None)
        context.wrap_socket.side_effect = [self.failure(c) for c in (9, 9, 62, 10)]
        output = io.StringIO()
        stop = iter((False, False, False, False, True)).__next__
        with redirect_stderr(output), patch("run_station.time.monotonic", side_effect=[0, 1, 60, 61]):
            serve(listener, context, receiver, stop)
        self.assertEqual(2, len(output.getvalue().splitlines()))
        self.assertNotIn("test-fixture-private-data", output.getvalue())
        receiver.exchange.assert_not_called()

    def test_door_retains_pending_counter_and_does_not_trigger_camera(self):
        from send_door_ring import operate, outbox_path
        with tempfile.TemporaryDirectory() as temp:
            fixtures = EndpointFixtures(Path(temp))
            door, key = fixtures.pairs["door"]
            args = Namespace(command="init", cert=str(door), key=str(key),
                             floor_fingerprint="f" * 64, server_name="floor", input="ring")
            db = outbox_path(temp)
            snapshot = Mock()
            output = io.StringIO()
            with patch("builtins.print"):
                self.assertEqual(0, operate(args, db))
            args.command = "ring"
            with redirect_stderr(output), patch("send_door_ring.exchange", side_effect=self.failure(9)):
                self.assertEqual(1, operate(args, db, snapshot=snapshot))
            snapshot.assert_not_called()
            self.assertIn("noch nicht gültig", output.getvalue())
            self.assertIn("denselben Ruf", output.getvalue())
            with closing(sqlite3.connect(db)) as connection:
                payload, = connection.execute("SELECT payload FROM door WHERE id=1").fetchone()
            self.assertEqual(encode_press(1, "ring"), DeviceOutbox(lambda: payload, lambda _: None).pending())


class RunStationTest(unittest.TestCase):
    def test_explicit_bind_rejects_wildcard_public_and_bad_port(self):
        for args in (("0.0.0.0", 4000), ("203.0.113.1", 4000), ("127.0.0.1", -1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                open_listener(*args)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux TCP TIME_WAIT semantics")
    def test_station_restarts_after_active_close_without_sharing_a_live_port(self):
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            endpoint = reserve.getsockname()
        with open_listener(*endpoint) as first:
            with self.assertRaises(OSError) as competing:
                open_listener(*endpoint)
            self.assertEqual(errno.EADDRINUSE, competing.exception.errno)
            with socket.create_connection(endpoint, timeout=1) as door:
                accepted, _ = first.accept()
                with accepted:
                    accepted.sendall(b"receipt")
                    # The floor actively closes this accepted connection first.
                    accepted.shutdown(socket.SHUT_WR)
                    self.assertEqual(b"receipt", door.recv(32))
                    self.assertEqual(b"", door.recv(32))
                    door.shutdown(socket.SHUT_WR)
                    accepted.settimeout(1)
                    self.assertEqual(b"", accepted.recv(32))
        with open_listener(*endpoint):
            with socket.create_connection(endpoint, timeout=1):
                pass

    def test_address_wait_stops_and_does_not_retry_other_errors(self):
        stop = Event()
        with patch("run_station.open_listener", side_effect=OSError(errno.EADDRNOTAVAIL, "waiting")) as bind, patch(
            "run_station.print", create=True,
        ), patch.object(stop, "wait", side_effect=lambda _: stop.set()) as wait:
            self.assertIsNone(wait_for_listener("192.168.1.2", 4000, stop))
        bind.assert_called_once_with("192.168.1.2", 4000)
        wait.assert_called_once_with(5)
        for error in (errno.EADDRINUSE, errno.EACCES):
            with self.subTest(error=error), patch("run_station.open_listener", side_effect=OSError(error, "fatal")) as bind:
                with self.assertRaises(OSError) as caught:
                    wait_for_listener("192.168.1.2", 4000, Event())
                self.assertEqual(error, caught.exception.errno)
                bind.assert_called_once_with("192.168.1.2", 4000)

    def test_real_sender_keeps_pending_until_paired_floor_is_back(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        fixtures = EndpointFixtures(home)
        door_cert, door_key = fixtures.pairs["door"]
        floor_cert, floor_key = fixtures.pairs["floor"]
        floor_state = home / "floor-state"
        floor_state.mkdir(mode=0o700)
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = str(reserve.getsockname()[1])

        def pin(cert):
            return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()

        def config(name, fields):
            path = home / name
            path.write_text("\n".join(f"{key} = {json.dumps(value)}" for key, value in fields.items()), encoding="utf-8")
            path.chmod(0o600)
            return str(path)

        door_settings = config("door.toml", {
            "port": int(port), "ca": fixtures.ca.name, "cert": door_cert.name, "key": door_key.name,
            "state-dir": ".", "server-name": "floor", "floor-fingerprint": pin(floor_cert), "input": "ring",
        })
        floor_settings = config("floor.toml", {
            "port": int(port), "ca": fixtures.ca.name, "cert": floor_cert.name, "key": floor_key.name,
            "state-dir": floor_state.name, "installation": "house", "floor": "floor", "door": "door",
            "door-fingerprint": pin(door_cert), "input": "ring", "without-audio": True,
        })

        command = (sys.executable, str(Path(__file__).with_name("run_station.py")), "--config", floor_settings)
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", int(port)))
            busy.listen(1)
            checked = subprocess.run((*command, "--check-config"), capture_output=True, text=True, timeout=5)
        self.assertEqual(0, checked.returncode, checked.stderr)
        self.assertIn("Netzwerk und Ton nicht geprüft.", checked.stdout)
        self.assertEqual([], list(floor_state.iterdir()))

        profile = Path(floor_settings)
        original = profile.read_text(encoding="utf-8")
        for old, new in ((pin(door_cert), "wrong-pin"), (floor_key.name, door_key.name)):
            with self.subTest(invalid=new):
                profile.write_text(original.replace(old, new), encoding="utf-8")
                checked = subprocess.run((*command, "--check-config"), capture_output=True, text=True, timeout=5)
                self.assertEqual(1, checked.returncode)
                self.assertEqual([], list(floor_state.iterdir()))
        profile.write_text(original, encoding="utf-8")

        def send(action):
            return subprocess.run((
                sys.executable, str(Path(__file__).with_name("send_door_ring.py")), action, "--config", door_settings,
            ), capture_output=True, text=True, timeout=10)

        self.assertEqual(1, send("status").returncode)
        status_file = home / "door-outbox.sqlite3"
        self.assertFalse(status_file.exists())
        with socket.socket() as endpoint:
            endpoint.bind(("127.0.0.1", int(port)))
            endpoint.listen(1)
            endpoint.setblocking(False)
            checked = send("check-config")
            self.assertEqual(0, checked.returncode, checked.stderr)
            self.assertIn("nichts gesendet", checked.stdout)
            self.assertFalse(status_file.exists())
            with self.assertRaises(BlockingIOError):
                endpoint.accept()
        door_profile = Path(door_settings)
        original_door = door_profile.read_text(encoding="utf-8")
        for old, new in ((door_key.name, floor_key.name), (fixtures.ca.name, "missing-ca.pem")):
            with self.subTest(invalid=new):
                door_profile.write_text(original_door.replace(old, new), encoding="utf-8")
                self.assertEqual(1, send("check-config").returncode)
                self.assertEqual(1, send("init").returncode)
                self.assertFalse(status_file.exists())
        door_profile.write_text(original_door, encoding="utf-8")
        self.assertEqual(0, send("init").returncode)
        self.assertIn("Bereit.", send("status").stdout)
        self.assertEqual(1, send("init").returncode)
        offline = send("ring")
        self.assertEqual(1, offline.returncode)
        self.assertIn("retry", offline.stderr)
        pending_bytes = status_file.read_bytes()
        self.assertIn("Ruf wartet", send("status").stdout)
        self.assertEqual(0, send("check-config").returncode)
        self.assertEqual(pending_bytes, status_file.read_bytes())
        self.assertEqual(1, send("ring").returncode)  # Cannot overwrite the pending event.

        # A real TLS handshake rejects a floor certificate whose validity has
        # not begun. The door retains its original pin and exact pending frame.
        future_floor = fixtures.reissue_not_yet_valid("floor")
        profile.write_text(original.replace(floor_cert.name, future_floor.name), encoding="utf-8")
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], "station did not become ready")
                self.assertEqual(b"Station bereit.\n", process.stdout.readline())
                rejected = send("retry")
                self.assertEqual(1, rejected.returncode)
                self.assertIn("TLS-Zertifikat noch nicht gültig", rejected.stderr)
                self.assertNotIn(future_floor.name, rejected.stderr)
                self.assertEqual(pending_bytes, status_file.read_bytes())
                with closing(sqlite3.connect(floor_state / "ring-ledger.sqlite3")) as ledger:
                    self.assertEqual(0, ledger.execute("SELECT COUNT(*) FROM device_receipts").fetchone()[0])
            finally:
                process.terminate()
                self.assertEqual(0, process.wait(timeout=5))
        profile.write_text(original, encoding="utf-8")
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0], "station did not become ready")
                self.assertEqual("Station bereit.", process.stdout.readline().decode().strip())
                self.assertIn("Ruf wartet", send("status").stdout)
                with sqlite3.connect(floor_state / "ring-ledger.sqlite3") as ledger:
                    self.assertEqual(0, ledger.execute("SELECT COUNT(*) FROM device_receipts").fetchone()[0])
                restored = send("retry")
                self.assertEqual(0, restored.returncode, restored.stderr)
                self.assertIn("Ruf bestätigt.", restored.stdout)
                self.assertIn("Kein ausstehender Ruf.", send("retry").stdout)
                self.assertIn("Bereit.", send("status").stdout)
                with closing(sqlite3.connect(floor_state / "ring-ledger.sqlite3")) as ledger:
                    self.assertEqual([(1,)], ledger.execute("SELECT counter FROM device_receipts").fetchall())
                self.assertEqual(0, send("ring").returncode)
                # Replace only the board input. The public watch command, pairing,
                # outbox, authenticated exchange and floor are the real ones.
                with Path(door_settings).open("a", encoding="utf-8") as profile_file:
                    profile_file.write('\ngpio-chip = "/dev/gpiochip0"\ngpio-line = 17\n')
                watched = subprocess.run(
                    [sys.executable, "-c",
                     "import sys; import send_door_ring as sender; "
                     "sender.watch = lambda chip, offset, ring, stop: ring(); "
                     "sys.exit(sender.main())", "watch", "--config", door_settings],
                    cwd=Path(__file__).parent, capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(0, watched.returncode, watched.stderr)
                self.assertIn("Ruf bestätigt.", watched.stdout)
                with sqlite3.connect(floor_state / "ring-ledger.sqlite3") as ledger:
                    self.assertEqual(3, ledger.execute("SELECT counter FROM device_receipts").fetchone()[0])
            finally:
                process.terminate()
                self.assertEqual(0, process.wait(timeout=5))

    def test_fresh_gpio_press_after_outage_or_lost_reply_never_plays_old_press(self):
        for lose_reply in (False, True):
            with self.subTest(already_accepted=lose_reply), tempfile.TemporaryDirectory() as work:
                self.check_gpio_recovery(Path(work), lose_reply)

    def check_gpio_recovery(self, home, lose_reply):
        fixtures = EndpointFixtures(home)
        door_cert, door_key = fixtures.pairs["door"]
        floor_cert, floor_key = fixtures.pairs["floor"]
        room = home / "floor"
        room.mkdir(mode=0o700)
        tone_file = home / "tone-count"
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = str(reserve.getsockname()[1])

        def pin(cert):
            return hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()

        directory = Path(__file__).parent
        door_args = (
            "--port", port, "--ca", str(fixtures.ca), "--cert", str(door_cert), "--key", str(door_key),
            "--state-dir", str(home), "--server-name", "floor", "--floor-fingerprint", pin(floor_cert),
            "--input", "ring", "--gpio-chip", "/dev/gpiochip0", "--gpio-line", "17",
        )
        floor_args = (
            "--port", port, "--ca", str(fixtures.ca), "--cert", str(floor_cert), "--key", str(floor_key),
            "--state-dir", str(room), "--installation", "house", "--floor", "floor", "--door", "door",
            "--door-fingerprint", pin(door_cert), "--input", "ring", "--without-audio",
        )
        init = subprocess.run([sys.executable, str(directory / "send_door_ring.py"), "init", *door_args],
                              check=True, capture_output=True, timeout=5)
        self.assertIn(b"kein Ruf gesendet", init.stdout)
        # Only the electrical input is substituted. Each invocation represents a
        # watch process with an ordinary released-then-pressed input.
        def press():
            return subprocess.run([sys.executable, "-c",
                                   "import sys; import send_door_ring as door; "
                                   "door.watch=lambda chip,line,ring,stop:ring(); sys.exit(door.main())",
                                   "watch", *door_args], cwd=directory, capture_output=True, text=True, timeout=8)

        if not lose_reply:
            offline = press()
            self.assertIn("Ruf nicht bestätigt.", offline.stderr)
            self.assertFalse(tone_file.exists())
        floor_script = """
import errno
import sys
from pathlib import Path
import run_station as floor
import station_receiver
path = Path(sys.argv.pop(1))
lose_reply = sys.argv.pop(1) == "1"
if not lose_reply:
    elapsed = 0
    open_listener = floor.open_listener
    class BootClock(floor.Event):
        def wait(self, seconds):
            global elapsed
            assert seconds == 5
            elapsed += seconds
            assert elapsed <= 75
            return self.is_set()
    def delayed_address(address, port):
        assert address == "127.0.0.1"
        assert not path.exists()
        assert not (path.parent / "floor" / "ring-ledger.sqlite3").exists()
        if elapsed < 75:
            raise OSError(errno.EADDRNOTAVAIL, "simulated network startup")
        return open_listener(address, port)
    floor.Event = BootClock
    floor.open_listener = delayed_address
def tone():
    with path.open("ab") as out:
        out.write(b"1")
chime = floor.StandaloneChime
floor.StandaloneChime = lambda ledger, audio: chime(ledger, tone)
encode = station_receiver.encode_ack
def maybe_drop(counter, event):
    if lose_reply and counter == 1:
        raise OSError("test discards first acknowledgement")
    return encode(counter, event)
station_receiver.encode_ack = maybe_drop
sys.exit(floor.main())
"""
        def await_tones(n):
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if tone_file.exists() and len(tone_file.read_bytes()) >= n:
                    break
                time.sleep(0.01)
            self.assertEqual(b"1" * n, tone_file.read_bytes() if tone_file.exists() else b"")

        with subprocess.Popen([sys.executable, "-c", floor_script, str(tone_file), str(int(lose_reply)),
                               *floor_args], cwd=directory, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0])
                self.assertEqual("Station bereit.", process.stdout.readline().decode().strip())
                if lose_reply:
                    self.assertIn("Ruf nicht bestätigt.", press().stderr)
                    await_tones(1)
                else:
                    self.assertFalse(tone_file.exists())
                second = press()
                self.assertIn("Ruf bestätigt.", second.stdout, second.stderr)
                await_tones(2 if lose_reply else 1)
                with sqlite3.connect(room / "ring-ledger.sqlite3") as ledger:
                    self.assertEqual(2, ledger.execute("SELECT counter FROM device_receipts").fetchone()[0])
                    retired = ledger.execute("SELECT counter FROM retired_counters").fetchone()
                    self.assertEqual(None if lose_reply else (1,), retired)
            finally:
                process.terminate()
                self.assertEqual(0, process.wait(timeout=5))

    def test_real_process_accepts_and_deduplicates_an_authenticated_ring_after_restart(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        fixtures = EndpointFixtures(home)
        cert, key = fixtures.pairs["floor"]
        leaf = fixtures.pairs["door"][0].read_text()
        pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(leaf)).hexdigest()
        for _ in range(2):
            with socket.socket() as reserve:
                reserve.bind(("127.0.0.1", 0))
                host, port = reserve.getsockname()
            command = (
                sys.executable, str(Path(__file__).with_name("run_station.py")),
                "--port", str(port), "--ca", str(fixtures.ca), "--cert", str(cert), "--key", str(key),
                "--state-dir", str(home), "--installation", "house", "--floor", "floor", "--door", "door",
                "--door-fingerprint", pin, "--input", "ring", "--without-audio",
            )
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                try:
                    self.assertTrue(select.select([process.stdout], [], [], 5)[0], "station did not become ready")
                    self.assertEqual("Station bereit.", process.stdout.readline().decode().strip())
                    with socket.create_connection((host, port), timeout=3) as raw:
                        with fixtures.context("door", False).wrap_socket(raw) as channel:
                            self.assertTrue(fixtures.authenticates(channel, "floor"))
                            channel.sendall(encode_press(1, "ring"))
                            with channel.makefile("rb") as stream:
                                response = decode_ack(stream.readline(96), 1)
                    if _ == 0:
                        first = response
                    else:
                        self.assertEqual(first, response)
                finally:
                    process.terminate()
                    self.assertEqual(0, process.wait(timeout=5))


if __name__ == "__main__":
    unittest.main()

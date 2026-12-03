"""Start the real standalone entry point with temporary TLS and no hardware."""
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
import unittest

from device_event_codec import decode_ack, encode_press
from run_station import open_listener
from loopback_test_credentials import EndpointFixtures


class RunStationTest(unittest.TestCase):
    def test_explicit_bind_rejects_wildcard_public_and_bad_port(self):
        for args in (("0.0.0.0", 4000), ("203.0.113.1", 4000), ("127.0.0.1", -1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                open_listener(*args)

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
                self.assertEqual(0, send("ring").returncode)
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

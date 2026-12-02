"""Start the real standalone entry point with temporary TLS and no hardware."""
import hashlib
from pathlib import Path
import select
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest

from device_event_codec import decode_ack, encode_press
from run_station import open_listener
from test_peer_tls_delivery import EndpointFixtures


class RunStationTest(unittest.TestCase):
    def test_explicit_bind_rejects_wildcard_public_and_bad_port(self):
        for args in (("0.0.0.0", 4000), ("203.0.113.1", 4000), ("127.0.0.1", -1)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                open_listener(*args)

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
                    process.wait(timeout=5)

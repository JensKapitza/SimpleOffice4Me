from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import unittest

from tools.android_motion_fixture_http import MotionFixture

ID = "29a25501-feab-4fdf-8ce9-4fa33d757f59"
COOKIES = [{"name": "session", "value": "synthetic-session"}]


@contextmanager
def fixture_server(location=f"/datalogger/channels/{ID}"):
    calls = []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return None

        def do_POST(self):
            calls.append((self.command, self.path, self.headers.get("Cookie"), self.headers.get("Host"),
                          self.headers.get("X-CSRF-Token")))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Set-Cookie", "session=synthetic-rolling-cookie")
            self.end_headers()

        def do_GET(self):
            calls.append((self.command, self.path, self.headers.get("Cookie"), self.headers.get("Host"), None))
            self.send_response(200)
            self.send_header("Set-Cookie", "session=synthetic-rolling-cookie")
            self.end_headers()
            self.wfile.write(b'{"samples":[]}')

    server = HTTPServer(("127.0.0.1", 0), Receiver)
    worker = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
    worker.start()
    try:
        yield MotionFixture(server.server_port), calls
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


class AndroidMotionFixtureTests(unittest.TestCase):
    def test_setup_and_read_do_not_follow_or_keep_session_refresh(self):
        with fixture_server() as (lab, calls):
            self.assertEqual(ID, lab.create_channel(COOKIES, "synthetic-csrf"))
            self.assertEqual(1, len(calls), "Fixture must not follow its redirect")
            self.assertEqual([], lab.samples(COOKIES, ID))
            self.assertEqual(
                [
                    ("POST", "/datalogger/channels", "session=synthetic-session", "127.0.0.1:8765", "synthetic-csrf"),
                    ("GET", f"/datalogger/channels/{ID}/data.json", "session=synthetic-session", "127.0.0.1:8765", None),
                ],
                calls,
            )

    def test_external_or_noncanonical_redirect_is_refused_without_following(self):
        for location in ("http://fixture.invalid/datalogger/channels/" + ID, "/documents/dashboard"):
            with self.subTest(location=location), fixture_server(location) as (lab, calls):
                with self.assertRaisesRegex(AssertionError, "canonical local channel"):
                    lab.create_channel(COOKIES, "synthetic-csrf")
                self.assertEqual(1, len(calls))

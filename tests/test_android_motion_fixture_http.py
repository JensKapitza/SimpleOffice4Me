from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
import unittest
from unittest.mock import Mock

from tools.android_motion_fixture_http import MotionFixture, webview_cookies

ID = "29a25501-feab-4fdf-8ce9-4fa33d757f59"
COOKIES = [{"name": "session", "value": "synthetic-session"}]


@contextmanager
def fixture_server(location=f"/datalogger/channels/{ID}", motion_status=403):
    calls = []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return None

        def do_POST(self):
            calls.append((self.command, self.path, self.headers.get("Cookie"), self.headers.get("Host"),
                          self.headers.get("X-CSRF-Token")))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path == "/datalogger/android-motion":
                self.send_response(motion_status)
                self.end_headers()
                return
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
    def test_cookie_read_targets_selected_webview_and_only_fixed_local_urls(self):
        page = Mock()
        page.url = "http://127.0.0.1:8765/datalogger/android-motion"
        session = page.context.new_cdp_session.return_value
        session.send.return_value = {"cookies": [dict(COOKIES[0], httpOnly=True)]}
        path = f"/datalogger/channels/{ID}/data.json"
        self.assertTrue(webview_cookies(page, path)[0]["httpOnly"])
        page.context.new_cdp_session.assert_called_once_with(page)
        session.send.assert_called_once_with(
            "Network.getCookies", {"urls": ["http://127.0.0.1:8765" + path]}
        )
        session.detach.assert_called_once_with()
        with self.assertRaises(ValueError):
            webview_cookies(page, "//external.invalid/")
        self.assertEqual(1, page.context.new_cdp_session.call_count)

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

    def test_stale_motion_csrf_requires_exact_rejection(self):
        from urllib.parse import parse_qs

        lab = MotionFixture(12345)
        lab._request = Mock(return_value=(403, "", b""))
        lab.reject_stale_motion_csrf(COOKIES, ID, "synthetic-stale-csrf")
        args, kwargs = lab._request.call_args
        self.assertEqual(("POST", "/datalogger/android-motion", COOKIES), args)
        self.assertEqual("synthetic-stale-csrf", kwargs["csrf"])
        body = parse_qs(kwargs["body"])
        self.assertEqual(["synthetic-stale-csrf"], body["_csrf_token"])
        self.assertEqual([ID], body["channel_id"])
        self.assertEqual(["acceleration"], body["kind"])
        self.assertEqual(["9.81"], body["value"])
        self.assertGreater(int(body["captured_at_ms"][0]), 0)
        for status in (200, 302, 400, 503):
            lab._request.return_value = (status, "", b"")
            with self.subTest(status=status), self.assertRaisesRegex(AssertionError, "not rejected"):
                lab.reject_stale_motion_csrf(COOKIES, ID, "synthetic-stale-csrf")
        with self.assertRaises(ValueError):
            lab.reject_stale_motion_csrf(COOKIES, "../external", "synthetic-stale-csrf")

    def test_stale_motion_csrf_uses_loopback_without_redirect_or_cookie_refresh(self):
        for status in (403, 302):
            with self.subTest(status=status), fixture_server(motion_status=status) as (lab, calls):
                if status == 403:
                    lab.reject_stale_motion_csrf(COOKIES, ID, "synthetic-stale-csrf")
                else:
                    with self.assertRaisesRegex(AssertionError, "not rejected"):
                        lab.reject_stale_motion_csrf(COOKIES, ID, "synthetic-stale-csrf")
                self.assertEqual(
                    [("POST", "/datalogger/android-motion", "session=synthetic-session",
                      "127.0.0.1:8765", "synthetic-stale-csrf")], calls)

    def test_external_or_noncanonical_redirect_is_refused_without_following(self):
        for location in ("http://fixture.invalid/datalogger/channels/" + ID, "/documents/dashboard"):
            with self.subTest(location=location), fixture_server(location) as (lab, calls):
                with self.assertRaisesRegex(AssertionError, "canonical local channel"):
                    lab.create_channel(COOKIES, "synthetic-csrf")
                self.assertEqual(1, len(calls))

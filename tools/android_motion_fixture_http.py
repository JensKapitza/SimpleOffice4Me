"""Isolated lab-only HTTP for synthetic emulator data, without a WebView cookie jar."""

from http.client import HTTPConnection
import json
import re
import time
from urllib.parse import urlencode, urlsplit

ORIGIN = "http://127.0.0.1:8765"
CHANNEL = re.compile(r"/datalogger/channels/([a-f0-9-]{36})\Z")
COOKIE_NAME = re.compile(r"[A-Za-z0-9_]{1,64}\Z")
COOKIE_VALUE = re.compile(r"[A-Za-z0-9_.~%+=:/-]{1,4096}\Z")
MAX_RESPONSE = 256 * 1024


def cookie_header(cookies):
    """Only matching cookies from the disposable local WebView; never log values."""
    pairs = []
    for entry in cookies:
        name, value = entry["name"], entry["value"]
        if COOKIE_NAME.fullmatch(name) and COOKIE_VALUE.fullmatch(value):
            pairs.append(f"{name}={value}")
    if not pairs or len(pairs) > 8:
        raise AssertionError("No bounded synthetic emulator session")
    return "; ".join(pairs)


def webview_cookies(page, path):
    """Read HttpOnly cookies for a fixed local path through the page CDP target."""
    if not page.url.startswith(ORIGIN + "/"):
        raise AssertionError("Expected the bundled WebView")
    if path != "/datalogger/channels" and not (
        path.endswith("/data.json") and CHANNEL.fullmatch(path.removesuffix("/data.json"))
    ):
        raise ValueError("Unexpected synthetic cookie scope")
    # Android WebView does not implement browser-level Storage.getCookies.
    # Network.getCookies on this page target does not need a browser context ID.
    session = page.context.new_cdp_session(page)
    try:
        return session.send("Network.getCookies", {"urls": [ORIGIN + path]})["cookies"]
    finally:
        session.detach()


class MotionFixture:
    def __init__(self, port):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Expected a local emulator tunnel")
        self._port = port

    def _request(self, method, path, cookies, *, body=None, csrf=None):
        headers = {"Host": "127.0.0.1:8765", "Cookie": cookie_header(cookies), "Connection": "close"}
        if csrf is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["X-CSRF-Token"] = csrf
            headers["Origin"] = ORIGIN
        conn = HTTPConnection("127.0.0.1", self._port, timeout=10)
        try:
            conn.request(method, path, body, headers)
            response = conn.getresponse()
            payload = response.read(MAX_RESPONSE + 1)
            if len(payload) > MAX_RESPONSE:
                raise AssertionError("Synthetic emulator response exceeded size limit")
            # Deliberately do not read Set-Cookie or auto-follow redirects.
            return response.status, response.getheader("Location", ""), payload
        finally:
            conn.close()

    def create_channel(self, cookies, csrf):
        if not COOKIE_VALUE.fullmatch(csrf):
            raise AssertionError("No bounded synthetic emulator CSRF token")
        body = urlencode({"name": "Synthetic motion acceptance", "unit": "m/s²"})
        status, location, _ = self._request("POST", "/datalogger/channels", cookies, body=body, csrf=csrf)
        target = urlsplit(location)
        match = CHANNEL.fullmatch(target.path)
        assert (status in (302, 303) and match and not target.query and not target.fragment
                and (not target.netloc and not target.scheme
                     or (target.scheme, target.netloc) == ("http", "127.0.0.1:8765"))), (
            "Channel setup did not return a canonical local channel"
        )
        return match[1]

    def reject_stale_motion_csrf(self, cookies, channel, stale_csrf):
        # Same fresh authenticated synthetic session, previous page's CSRF;
        # use a valid-shaped sample and require rejection before any write.
        if not CHANNEL.fullmatch("/datalogger/channels/" + channel) or not COOKIE_VALUE.fullmatch(stale_csrf):
            raise ValueError("Invalid synthetic motion scope")
        body = urlencode({"_csrf_token": stale_csrf, "channel_id": channel,
                          "kind": "acceleration", "value": "9.81",
                          "captured_at_ms": str(int(time.time() * 1000))})
        status, _, _ = self._request("POST", "/datalogger/android-motion", cookies, body=body, csrf=stale_csrf)
        if status != 403:
            raise AssertionError("Previous native page CSRF was not rejected by the fresh session")

    def samples(self, cookies, channel):
        path = "/datalogger/channels/" + channel
        if not CHANNEL.fullmatch(path):
            raise ValueError("Invalid synthetic channel")
        status, _, content = self._request("GET", path + "/data.json", cookies)
        if status != 200:
            raise AssertionError("Could not read the synthetic motion channel")
        data = json.loads(content)
        if not isinstance(data, dict) or not isinstance(data.get("samples"), list):
            raise AssertionError("Invalid synthetic sample response")
        return data["samples"]

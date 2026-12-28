"""Actual loopback Playwright HTTP acceptance for the all-pages JSON probe."""
from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import sys
import threading
import unittest
from urllib.parse import urlsplit
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # The full Main unit suite also runs without the optional web-export extra.
    sync_playwright = None
from werkzeug.serving import make_server

from app import app
from tests.http_api_fixture import PublicHttpTestCase


BROWSER_DIR = Path(__file__).resolve().parent / "browser"
if str(BROWSER_DIR) not in sys.path:
    sys.path.insert(0, str(BROWSER_DIR))

from quick_search_collection_smoke import probe_quick_search_collection  # noqa: E402
from route_inventory import main as export_route_inventory  # noqa: E402


class FlaskRequestContext:
    """Small adapter retaining actual Flask HTTP response semantics."""

    def __init__(self, client):
        self.client = client

    def get(self, url, *, max_redirects, headers=None):
        if max_redirects != 0:
            raise AssertionError("The explicit probe must not follow redirects")
        response = self.client.get(urlsplit(url).path, headers=headers or {}, follow_redirects=False)

        class Result:
            status = response.status_code
            headers = {key.lower(): value for key, value in response.headers.items()}
            text = staticmethod(lambda: response.get_data(as_text=True))
            json = staticmethod(response.get_json)

        result = Result()
        result.url = url
        return result


class BrowserQuickSearchContractTests(PublicHttpTestCase):
    def test_live_inventory_keeps_only_quick_search_html_as_navigation(self):
        output = StringIO()
        with redirect_stdout(output):
            export_route_inventory()
        routes = {route["rule"]: route for route in json.loads(output.getvalue())["routes"]}
        collection = routes["/documents/quick-search/collection"]
        self.assertEqual("documents.quick_search_collection", collection["endpoint"])
        self.assertFalse(collection["browser_candidate"])
        self.assertEqual("non-page-get", collection["skip_reason"])
        self.assertTrue(routes["/documents/quick-search"]["browser_candidate"])

    def test_scoped_probe_uses_real_authenticated_flask_response_and_no_redirects(self):
        base_url = "http://127.0.0.1:8080"
        self.assertEqual({"shell": 200, "unscoped": 404, "scoped": 200},
                         probe_quick_search_collection(FlaskRequestContext(self.client), base_url=base_url))
        with self.assertRaisesRegex(RuntimeError, "authenticated HTML"):
            probe_quick_search_collection(FlaskRequestContext(app.test_client()), base_url=base_url)

    @unittest.skipUnless(sync_playwright is not None, "optional Playwright API client; actual manual browser gate mandatory")
    def test_existing_authenticated_request_context_probes_scope_without_navigation(self):
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            base_url = f"http://127.0.0.1:{server.server_port}"
            try:
                name = app.config.get("SESSION_COOKIE_NAME", "session")
                cookie = self.client.get_cookie(name)
                self.assertIsNotNone(cookie)
                with sync_playwright() as playwright:
                    # No browser binary: actual Playwright HTTP client and
                    # existing authenticated synthetic Flask session.
                    api = playwright.request.new_context(storage_state={"cookies": [{
                        "name": name, "value": cookie.value, "domain": "127.0.0.1",
                        "path": "/", "expires": -1, "httpOnly": True,
                        "secure": False, "sameSite": "Lax",
                    }], "origins": []})
                    try:
                        result = probe_quick_search_collection(api, base_url=base_url)
                        self.assertEqual({"shell": 200, "unscoped": 404, "scoped": 200}, result)
                    finally:
                        api.dispose()
                    anonymous = playwright.request.new_context()
                    try:
                        with self.assertRaisesRegex(RuntimeError, "authenticated HTML"):
                            probe_quick_search_collection(anonymous, base_url=base_url)
                    finally:
                        anonymous.dispose()
            finally:
                server.shutdown()
                worker.join(timeout=3)

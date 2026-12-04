"""Mobile Chromium coverage for the shared reaction-room setup controls."""
from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # Browser testing is optional in minimal environments.
    sync_playwright = None

from werkzeug.serving import make_server

from app import app
from app import db as database
from app.password_security import hash_password
from tests.test_kids_reaction_rooms import PAGE


class ReactionRoomsMobileBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None or not shutil.which("chromium"):
            raise unittest.SkipTest("Playwright and system Chromium are required")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {key: app.config.get(key) for key in (
            "DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION",
        )}
        root = Path(self.temp.name)
        app.config.update(DATABASE=str(root / "auth.sqlite"), DOCUMENT_ROOT=str(root / "documents"),
                          TESTING=True, TEST_CSRF_PROTECTION=False)
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.execute(
                "INSERT INTO user(username,password,display_name,is_admin,is_disabled,auth_version,created_at,updated_at) "
                "VALUES (?,?,?,0,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("rooms-mobile", hash_password("rooms-mobile-password"), "Rooms mobile"),
            )
            db.commit()
        client = app.test_client()
        client.post("/auth/login", data={
            "username": "rooms-mobile", "password": "rooms-mobile-password",
        })
        cookie = client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.cookie = cookie.value
        client.set_cookie(cookie.key, cookie.value, domain="192.168.5.10")
        page_response = client.get(PAGE, base_url="https://192.168.5.10:8443")
        if page_response.status_code != 200:
            self.fail(f"The signed-in mobile fixture could not open the room page: {page_response.status_code}")
        self.html = page_response.get_data(as_text=True)
        self.html = self.html.replace("</body>", """
<script>
window.fetch = async (_url, options) => ({json: async () => ({
  role: "host", token: "fixture-station-token", station: 1, stations: [1, 2],
  phase: "lobby", mode: "practice", turn: 1, sequence: [], target: null,
  rows: [], scores: [], winner: null, join_code: "ABCDEFGH"
})});
</script>
</body>
""")
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        if hasattr(self, "server"):
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
        app.config.update(self.saved)
        self.temp.cleanup()

    def test_order_mode_is_reachable_and_fits_phone_viewport(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=shutil.which("chromium"), headless=True, args=["--no-sandbox"],
            )
            try:
                context = browser.new_context(
                    viewport={"width": 390, "height": 844}, device_scale_factor=1,
                    is_mobile=True, has_touch=True, service_workers="block",
                )
                page = context.new_page()
                page.goto(self.origin, wait_until="domcontentloaded")
                page.set_content(self.html, wait_until="domcontentloaded")
                mode = page.locator("[data-room-mode]")
                page.locator("[data-room-host]").tap()
                mode.wait_for(state="visible")
                self.assertTrue(mode.is_visible())
                self.assertEqual(["practice", "duel", "ordered"], mode.locator("option").evaluate_all(
                    "items => items.map(item => item.value)"))
                mode.select_option("ordered")
                self.assertEqual("ordered", mode.input_value())
                self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
                box = mode.bounding_box()
                self.assertGreaterEqual(box["height"], 36)
                self.assertLessEqual(box["x"] + box["width"], 390)
            finally:
                context.close()
                browser.close()

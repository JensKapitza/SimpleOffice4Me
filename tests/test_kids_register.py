"""The Kids play shop uses one state for touch and keyboard and never saves."""
from __future__ import annotations

import shutil
import subprocess
import threading
import unittest
from pathlib import Path

from werkzeug.serving import make_server

from app import app
from tests.http_api_fixture import PublicHttpTestCase

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


GAME = "/kids/lernen/kasse"


class KidsRegisterTests(PublicHttpTestCase):
    def test_dashboard_and_private_game(self):
        dashboard = self.client.get("/kids/")
        self.assertIn(f'href="{GAME}"', dashboard.text)
        page = self.client.get(GAME)
        self.assertEqual(200, page.status_code)
        self.assertEqual("private, no-store", page.headers["Cache-Control"])
        self.assertEqual("no-referrer", page.headers["Referrer-Policy"])
        self.assertEqual("noindex, nofollow", page.headers["X-Robots-Tag"])
        self.assertEqual(9, page.text.count("data-register-add="))
        self.assertIn("kids_register.js", page.text)
        response = app.test_client().get(GAME)
        self.assertEqual(302, response.status_code)
        self.assertIn("/auth/login", response.headers["Location"])

    @unittest.skipUnless(shutil.which("node"), "Node is needed for the local register behavior")
    def test_register_frontend_state(self):
        path = Path(__file__).with_name("kids_register.test.cjs")
        subprocess.run(["node", "--test", str(path)], check=True, timeout=20)

    @unittest.skipIf(sync_playwright is None, "Install the existing web-export test extra and Chromium")
    def test_touch_and_keyboard_share_receipt_and_never_mutate_server(self):
        server = make_server("127.0.0.1", 0, app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        with sync_playwright() as pw, pw.chromium.launch() as browser:
            for language, viewport in (("de", {"width": 390, "height": 850}),
                                       ("en", {"width": 1280, "height": 800})):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                cookie = self.client.get_cookie(name)
                with browser.new_context(viewport=viewport, has_touch=language == "de",
                                         service_workers="block") as context:
                    context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                    page = context.new_page()
                    writes, external, errors = [], [], []
                    page.on("pageerror", lambda exc: errors.append(str(exc)))

                    def allow(route):
                        request = route.request
                        if not request.url.startswith(origin + "/"):
                            external.append(request.url)
                            route.abort()
                        elif request.method not in {"GET", "HEAD"}:
                            writes.append(request.url)
                            route.abort()
                        else:
                            route.continue_()

                    page.route("**/*", allow)
                    page.goto(origin + "/kids/", wait_until="domcontentloaded")
                    entry = page.locator(f'main a[href="{GAME}"]')
                    (entry.tap if language == "de" else entry.click)()
                    expect(page).to_have_url(origin + GAME)
                    expect(page.locator("main h1")).to_contain_text("Lernkasse" if language == "de" else "Play shop")
                    product = page.locator("[data-register-add]")
                    finish = page.locator("[data-register-finish]")
                    clear = page.locator("[data-register-clear]")
                    next_receipt = page.locator("[data-register-next]")
                    total = page.locator("[data-register-total]")
                    expect(product).to_have_count(9)
                    expect(product.first).to_be_enabled()
                    expect(finish).to_be_disabled()
                    expect(clear).to_be_disabled()
                    (product.first.tap if language == "de" else product.first.click)()
                    mode = page.locator('[data-register-mode][value="keyboard"]')
                    product.first.focus()
                    page.keyboard.press("2")
                    expect(total).to_have_text("1 €" if language == "de" else "€1")
                    mode.check()
                    mode.focus()
                    expect(page.locator("[data-register-shortcuts]")).to_be_visible()
                    page.keyboard.press("2")
                    page.keyboard.press("3")
                    initial_total = "6 €" if language == "de" else "€6"
                    expect(total).to_have_text(initial_total)
                    expect(page.locator("[data-register-row]:visible [data-register-quantity]")).to_have_text(["1", "1", "1"])
                    page.keyboard.down("1")
                    page.keyboard.down("1")
                    page.keyboard.up("1")
                    expect(total).to_have_text("7 €" if language == "de" else "€7")
                    clear.press("Enter")
                    expect(product.first).to_be_focused()
                    expect(clear).to_be_disabled()
                    expect(page.locator("[data-register-row]:visible")).to_have_count(0)
                    page.keyboard.press("7")
                    expect(product.nth(6).locator("kbd")).to_be_visible()
                    expect(page.locator("[data-register-row]:visible")).to_contain_text("Pommes" if language == "de" else "Fries")
                    finish.press("Enter")
                    expect(next_receipt).to_be_focused()
                    page.keyboard.press("3")
                    expect(total).to_have_text("4 €" if language == "de" else "€4")
                    next_receipt.press("Enter")
                    expect(product.first).to_be_focused()
                    expect(page.locator("[data-register-number]")).to_have_text("2")
                    for _ in range(13):
                        page.keyboard.press("3")
                    expect(page.locator("[data-register-quantity]").nth(2)).to_have_text("12")
                    expect(product.first).to_have_attribute("aria-disabled", "true")
                    page.reload(wait_until="domcontentloaded")
                    expect(page.locator("[data-register-number]")).to_have_text("1")
                    expect(page.locator("[data-register-row]:visible")).to_have_count(0)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertEqual([], writes)
                    self.assertEqual([], external)
                    self.assertEqual([], errors)


if __name__ == "__main__":
    unittest.main()

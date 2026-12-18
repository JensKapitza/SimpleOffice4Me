"""Native disclosure controls and standard focus flow in the main navigation."""
from html.parser import HTMLParser
import importlib.util
from pathlib import Path
import threading
import unittest


class NavigationMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.toggles = []
        self.labels = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if values.get("data-bs-toggle") == "dropdown":
            self.toggles.append((tag, values))
        if tag == "ul" and "dropdown-menu" in values.get("class", "").split():
            self.labels.append(values.get("aria-labelledby"))


class MainNavigationMarkupTests(unittest.TestCase):
    def test_groups_are_native_buttons_with_no_custom_tab_order(self):
        template = Path(__file__).resolve().parents[1] / "templates" / "documents" / "nav.html"
        nav = NavigationMarkup()
        nav.feed(template.read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(nav.toggles), 8)
        ids = []
        for tag, attrs in nav.toggles:
            with self.subTest(control=attrs.get("id")):
                self.assertEqual("button", tag)
                self.assertEqual("button", attrs.get("type"))
                self.assertEqual("false", attrs.get("aria-expanded"))
                self.assertNotIn("tabindex", attrs)
                self.assertNotIn("href", attrs)
                self.assertNotIn("role", attrs)
                ids.append(attrs["id"])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertCountEqual(ids, nav.labels)


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the browser extra")
class MainNavigationBrowserTests(unittest.TestCase):
    def test_open_with_space_and_return_with_escape(self):
        from playwright.sync_api import Error, expect, sync_playwright
        from werkzeug.serving import make_server

        from app import app
        from tests.http_api_fixture import PublicHttpTestCase

        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch()
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("install Playwright Chromium")
                raise
            self.addCleanup(browser.close)
            fixture = PublicHttpTestCase()
            self.addCleanup(fixture.doCleanups)
            fixture.setUp()
            cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
            cookie = fixture.client.get_cookie(cookie_name)
            self.assertIsNotNone(cookie)
            with make_server("127.0.0.1", 0, app, threaded=True) as server:
                origin = f"http://127.0.0.1:{server.server_port}"
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    for width in (390, 1280, 1440):
                        with self.subTest(width=width), browser.new_context(
                            viewport={"width": width, "height": 850}, service_workers="block",
                        ) as context:
                            context.add_cookies([{
                                "name": cookie_name, "value": cookie.value, "url": origin,
                            }])
                            page = context.new_page()
                            self.assertEqual(200, page.goto(origin + "/documents/").status)
                            navbar = page.locator("nav.app-navbar")
                            toggler = navbar.locator(".navbar-toggler")
                            work = navbar.locator("#nav-work")
                            first = navbar.locator('ul[aria-labelledby="nav-work"] a').first
                            if width < 1400:
                                expect(work).to_be_hidden()
                                toggler.focus()
                                page.keyboard.press("Enter")
                            expect(work).to_be_visible()
                            index_link = navbar.locator('a[href="/funktionen"]')
                            index_link.focus()
                            page.keyboard.press("Tab")
                            expect(work).to_be_focused()
                            page.keyboard.press("Space")
                            expect(work).to_have_attribute("aria-expanded", "true")
                            page.keyboard.press("Tab")
                            expect(first).to_be_focused()
                            page.keyboard.press("Escape")
                            expect(work).to_be_focused()
                            expect(first).to_be_hidden()
                            expect(work).to_have_attribute("aria-expanded", "false")
                            page.keyboard.press("Enter")
                            expect(first).to_be_visible()
                            page.keyboard.press("Escape")
                            page.keyboard.press("Shift+Tab")
                            expect(index_link).to_be_focused()
                finally:
                    server.shutdown()
                    thread.join(timeout=5)

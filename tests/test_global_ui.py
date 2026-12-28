from pathlib import Path
import importlib.util
from threading import Thread
from unittest.mock import patch
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class GlobalUiQuickWinsTest(unittest.TestCase):
    def test_layout_loads_accessibility_helpers_after_translations(self):
        layout = (ROOT / "templates" / "layout.html").read_text(encoding="utf-8")
        self.assertIn('class="skip-link" href="#main-content"', layout)
        self.assertLess(layout.index("js/i18n.js"), layout.index("js/global_ui.js"))

    def test_helper_has_keyboard_and_repeat_submit_guards(self):
        script = (ROOT / "static" / "js" / "global_ui.js").read_text(encoding="utf-8")
        self.assertIn('key === "/"', script)
        self.assertIn('key === "k"', script)
        self.assertIn('event.ctrlKey || event.metaKey', script)
        self.assertIn('input.type = "search"', script)
        self.assertIn('setAttribute("role", "search")', script)
        self.assertIn('form.dataset.allowMultipleSubmit', script)
        self.assertIn('setAttribute("aria-busy", "true")', script)
        self.assertIn('window.addEventListener("pageshow"', script)
        self.assertIn('rel.add("noopener")', script)

    @unittest.skipUnless(shutil.which("node"), "Node.js not installed")
    def test_shared_search_keyboard_dispatch(self):
        suite = Path(__file__).with_name("search_shortcuts.test.cjs")
        result = subprocess.run(["node", "--test", str(suite)], capture_output=True,
                                text=True, timeout=30, check=False)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_mobile_nav_dropdown_toggles_do_not_close_the_navbar(self):
        script = (ROOT / "static" / "js" / "global_ui.js").read_text(encoding="utf-8")
        dropdown_guard = 'navLink.matches(\'[data-bs-toggle="dropdown"]\')'
        href_guard = 'navLink.getAttribute("href") === "#"' 
        collapse_hide = 'window.bootstrap.Collapse.getOrCreateInstance(collapse, {toggle: false}).hide()'
        self.assertIn(dropdown_guard, script)
        self.assertIn(href_guard, script)
        self.assertIn(collapse_hide, script)
        self.assertLess(script.index(dropdown_guard), script.index(collapse_hide))


    def test_local_search_http_entry_de_en(self):
        from bs4 import BeautifulSoup
        from tests.http_api_fixture import PublicHttpTestCase

        fixture = PublicHttpTestCase()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        for language, label in (("de", "Schnellsuche"), ("en", "Quick search")):
            with self.subTest(language=language), fixture.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            with patch("app.v3_search_routes.enabled", return_value=False):
                result = fixture.client.get("/documents/")
            self.assertEqual(200, result.status_code)
            markup = BeautifulSoup(result.data, "html.parser")
            search = markup.select_one("#global-quick-search")
            self.assertEqual("search", search["type"])
            self.assertEqual(label, markup.select_one('label[for="global-quick-search"]').get_text(strip=True))
            self.assertIsNotNone(search.find_parent("form").select_one('button[type="submit"]'))
            self.assertIsNone(markup.select_one("#v3-command-palette"))
            with patch("app.v3_search_routes.enabled", return_value=True):
                palette_result = fixture.client.get("/documents/")
            self.assertEqual(200, palette_result.status_code)
            palette_markup = BeautifulSoup(palette_result.data, "html.parser")
            self.assertIsNotNone(palette_markup.select_one("#v3-command-palette"))
            self.assertIn("js/global_ui.js", str(markup))

    @unittest.skipUnless(importlib.util.find_spec("playwright"), "install the browser extra")
    def test_local_search_escape_keeps_focus_and_native_tab_order(self):
        from playwright.sync_api import Error, expect, sync_playwright
        from werkzeug.serving import make_server
        from app import app
        from tests.http_api_fixture import PublicHttpTestCase

        with sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch()
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("install Playwright Chromium")
                raise
            fixture = PublicHttpTestCase()
            self.addCleanup(fixture.doCleanups)
            fixture.setUp()
            cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
            with patch("app.v3_search_routes.enabled", return_value=False), make_server(
                "127.0.0.1", 0, app, threaded=True,
            ) as server:
                origin = f"http://127.0.0.1:{server.server_port}"
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    for language in ("de", "en"):
                        with fixture.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        cookie = fixture.client.get_cookie(cookie_name)
                        for width in (390, 1280, 1440):
                            with self.subTest(language=language, width=width), browser.new_context(
                                viewport={"width": width, "height": 850}, service_workers="block",
                            ) as context:
                                context.route("**/*", lambda route: route.continue_()
                                              if route.request.url.startswith(origin + "/") else route.abort())
                                context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                page = context.new_page()
                                expect_response = page.goto(origin + "/documents/")
                                self.assertEqual(200, expect_response.status)
                                expect(page.locator("html")).to_have_attribute("lang", language)
                                nav = page.locator("nav.app-navbar")
                                search = nav.locator("#global-quick-search")
                                if width < 1400:
                                    nav.locator(".navbar-toggler").focus()
                                    page.keyboard.press("Enter")
                                expect(search).to_be_visible()
                                submit = search.locator("xpath=ancestor::form").locator('button[type="submit"]').first
                                submit.focus()
                                page.keyboard.press("Shift+Tab")
                                expect(search).to_be_focused()
                                page.keyboard.press("Escape")
                                expect(search).to_be_focused()
                                page.keyboard.press("Tab")
                                expect(submit).to_be_focused()
                                page.keyboard.press("Control+k")
                                expect(search).to_be_focused()
                                page.keyboard.press("Escape")
                                expect(search).to_be_focused()
                                page.keyboard.press("Tab")
                                expect(submit).to_be_focused()
                                self.assertEqual(origin + "/documents/", page.url)
                finally:
                    server.shutdown()
                    thread.join(timeout=5)
                    browser.close()


if __name__ == "__main__":
    unittest.main()

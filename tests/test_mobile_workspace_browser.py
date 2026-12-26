"""Browser coverage: mobile quick-access bar and action button behavior."""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # Browser extras are optional for the regular unit suite.
    sync_playwright = None

from werkzeug.serving import make_server

from app import app
from app import db as database
from app.password_security import hash_password


class MobileWorkspaceBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        required = os.environ.get("SIMPLEOFFICE_MOBILE_WORKSPACE_BROWSER") == "1"
        if required and sync_playwright is None:
            raise RuntimeError("The required mobile workspace browser test needs Playwright")
        cls.chromium_path = None if required else shutil.which("chromium")
        if not required and (sync_playwright is None or not cls.chromium_path):
            raise unittest.SkipTest("Playwright and system Chromium are required")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved = {key: app.config.get(key) for key in (
            "DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION",
            "ALLOW_PUBLIC_REGISTRATION",
        )}
        self.root = Path(self.temp.name) / "documents"
        app.config.update(
            DATABASE=str(Path(self.temp.name) / "documents.sqlite"),
            DOCUMENT_ROOT=str(self.root), TESTING=True,
            TEST_CSRF_PROTECTION=False, ALLOW_PUBLIC_REGISTRATION="1",
        )
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.execute(
                "INSERT INTO user(username,password,display_name,is_admin,is_disabled,"
                "auth_version,created_at,updated_at) VALUES (?,?,?,0,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("mobile-tester", hash_password("mobile-tester-password"), "Mobile tester"),
            )
            db.commit()
        client = app.test_client()
        client.post("/auth/login", data={
            "username": "mobile-tester", "password": "mobile-tester-password",
        })
        cookie = client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        self.cookie = cookie.value
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        if hasattr(self, "server"):
            self.server.shutdown()
            self.thread.join(timeout=5)
        app.config.update(self.saved)
        self.temp.cleanup()

    def _context(self, browser, **kwargs):
        context = browser.new_context(**kwargs)
        context.add_cookies([{
            "name": app.config.get("SESSION_COOKIE_NAME", "session"),
            "value": self.cookie, "url": self.origin,
        }])
        return context

    def test_mobile_bar_navigates_with_one_tap(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=self.chromium_path, headless=True, args=["--no-sandbox"],
            )
            try:
                context = self._context(
                    browser, viewport={"width": 390, "height": 844},
                    is_mobile=True, has_touch=True,
                )
                page = context.new_page()
                page.goto(self.origin + "/documents/", wait_until="domcontentloaded")
                bar = page.locator("[data-mobile-bar]")
                self.assertTrue(bar.is_visible())
                self.assertEqual(5, bar.locator("a[data-mobile-link]").count())
                with page.expect_navigation(wait_until="domcontentloaded"):
                    bar.locator('a[data-mobile-link="/documents/calendar"]').tap()
                self.assertIn("/documents/calendar", page.url)
                current = bar.locator('a[data-mobile-link][aria-current="page"]')
                self.assertEqual(1, current.count())
                self.assertEqual("/documents/calendar", current.get_attribute("data-mobile-link"))
                box = bar.locator("a[data-mobile-link]").first.bounding_box()
                self.assertGreaterEqual(box["height"], 44)
            finally:
                context.close()
                browser.close()

    def test_fab_expands_contextual_actions(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=self.chromium_path, headless=True, args=["--no-sandbox"],
            )
            try:
                context = self._context(
                    browser, viewport={"width": 390, "height": 844},
                    is_mobile=True, has_touch=True,
                    permissions=["clipboard-read", "clipboard-write"],
                )
                page = context.new_page()
                page.goto(self.origin + "/tasks/", wait_until="domcontentloaded")
                toggle = page.locator("[data-mobile-fab-toggle]")
                self.assertTrue(toggle.is_visible())
                menu = page.locator("[data-mobile-fab-menu]")
                self.assertFalse(menu.is_visible())
                toggle.focus()
                page.keyboard.press("Enter")
                self.assertTrue(menu.is_visible())
                self.assertEqual("true", toggle.get_attribute("aria-expanded"))
                actions = menu.locator("[data-mobile-action]:not([hidden])")
                self.assertGreaterEqual(actions.count(), 4)
                first = actions.first.get_attribute("data-mobile-action")
                self.assertEqual("resubmit", first)
                page.keyboard.press("Tab")
                self.assertTrue(actions.first.evaluate("(node) => node === document.activeElement"))
                page.keyboard.press("Escape")
                self.assertTrue(toggle.evaluate("(node) => node === document.activeElement"))
                self.assertEqual("false", toggle.get_attribute("aria-expanded"))
                toggle.tap()
                self.assertTrue(menu.is_visible())
                menu.locator('[data-mobile-action="copy"]').tap()
                page.wait_for_function(
                    "() => document.querySelector('[data-mobile-feedback]').textContent === '✓'",
                    timeout=5000,
                )
                pasted = page.evaluate("() => navigator.clipboard.readText()")
                self.assertIn("/tasks/", pasted)
                page.keyboard.press("Escape")
                self.assertFalse(menu.is_visible())
            finally:
                context.close()
                browser.close()

    def test_fab_landscape_native_tab_scrolls_to_actions(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=self.chromium_path, headless=True, args=["--no-sandbox"],
            )
            context = None
            try:
                context = self._context(browser, viewport={"width": 740, "height": 360},
                                        is_mobile=True, has_touch=True)
                page = context.new_page()
                page.goto(self.origin + "/tasks/", wait_until="domcontentloaded")
                start_url = page.url
                toggle = page.locator("[data-mobile-fab-toggle]")
                menu = page.locator("[data-mobile-fab-menu]")
                self.assertTrue(toggle.is_visible())
                self.assertFalse(menu.is_visible())
                page.evaluate("""() => {
                    const fab = document.querySelector('[data-mobile-fab]');
                    const probe = document.createElement('button');
                    probe.type = 'button'; probe.id = 'workspace-after-probe';
                    probe.textContent = 'After workspace (test only)';
                    fab.after(probe);
                    window.workspaceActionClicks = 0;
                    fab.addEventListener('click', event => {
                        if (event.target instanceof Element && event.target.closest('[data-mobile-action]'))
                            window.workspaceActionClicks++;
                    }, true);
                }""")
                probe = page.locator("#workspace-after-probe")
                def focused(locator):
                    return locator.evaluate("node => node === document.activeElement")
                toggle.focus()
                page.keyboard.press("Enter")
                self.assertTrue(menu.is_visible())
                self.assertEqual("true", toggle.get_attribute("aria-expanded"))
                actions = menu.locator("[data-mobile-action]:not([hidden])")
                self.assertEqual(["resubmit", "task", "copy", "share"], actions.evaluate_all(
                    "nodes => nodes.map(node => node.dataset.mobileAction)"))
                self.assertTrue(menu.evaluate("node => node.scrollHeight > node.clientHeight"))
                for index in range(4):
                    page.keyboard.press("Tab")
                    self.assertTrue(focused(actions.nth(index)), f"native Tab action {index}")
                    self.assertGreaterEqual(actions.nth(index).bounding_box()["height"], 48)
                self.assertGreater(menu.evaluate("node => node.scrollTop"), 0)
                last_box, menu_box = actions.last.bounding_box(), menu.bounding_box()
                self.assertLessEqual(last_box["y"] + last_box["height"], menu_box["y"] + menu_box["height"])
                page.keyboard.press("Tab")
                self.assertTrue(focused(probe), "open menu must not trap native Tab")
                for index in range(3, -1, -1):
                    page.keyboard.press("Shift+Tab")
                    self.assertTrue(focused(actions.nth(index)), f"native reverse Tab action {index}")
                page.keyboard.press("Shift+Tab")
                self.assertTrue(focused(toggle))
                page.keyboard.press("Tab")
                self.assertTrue(focused(actions.first))
                page.keyboard.press("Escape")
                self.assertFalse(menu.is_visible())
                self.assertEqual("false", toggle.get_attribute("aria-expanded"))
                self.assertTrue(focused(toggle))
                page.keyboard.press("Tab")
                self.assertTrue(focused(probe), "closed actions must leave natural Tab order")
                page.keyboard.press("Shift+Tab")
                self.assertTrue(focused(toggle))
                toggle.tap()
                self.assertTrue(menu.is_visible())
                probe.click()
                self.assertFalse(menu.is_visible())
                self.assertEqual("false", toggle.get_attribute("aria-expanded"))
                self.assertEqual(start_url, page.url)
                self.assertEqual(0, page.evaluate("window.workspaceActionClicks"))
            finally:
                if context is not None:
                    context.close()
                browser.close()

    def test_desktop_hides_mobile_workspace(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=self.chromium_path, headless=True, args=["--no-sandbox"],
            )
            try:
                context = self._context(browser, viewport={"width": 1280, "height": 900})
                page = context.new_page()
                page.goto(self.origin + "/documents/", wait_until="domcontentloaded")
                self.assertFalse(page.locator("[data-mobile-bar]").is_visible())
                self.assertFalse(page.locator("[data-mobile-fab-toggle]").is_visible())
            finally:
                context.close()
                browser.close()


if __name__ == "__main__":
    unittest.main()

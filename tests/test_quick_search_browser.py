"""Browser coverage: live quick search, keyboard navigation, preview and recents."""
from __future__ import annotations

import io
import os
import re
import shutil
import tempfile
import threading
import unittest
from pathlib import Path

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # Browser extras are optional for the regular unit suite.
    sync_playwright = None

from werkzeug.serving import make_server

from app import app
from app import db as database
from app.calendar_store import CalendarStore
from app.object_store import ObjectStore
from app.password_security import hash_password
from app.settings_store import SettingsStore


class QuickSearchBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sync_playwright is None or (not shutil.which("chromium") and not os.getenv("SIMPLEOFFICE_QUICK_REVEAL_BROWSER")):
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
                ("search-browser", hash_password("search-browser-password"), "Search tester"),
            )
            db.commit()
        client = app.test_client()
        client.post("/auth/login", data={
            "username": "search-browser", "password": "search-browser-password",
        })
        cookie = client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        self.cookie = cookie.value
        store = ObjectStore(self.root)
        store.create({"name": "Live Test Alpha", "type": "Gerät"}, "search-browser")
        store.create({"name": "Live Test Beta", "type": "Gerät"}, "search-browser")
        store.create({"name": 'Live <script>alert("x")</script> Gamma', "type": "Gerät"}, "search-browser")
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

    def test_saved_quick_search_document_reveals_id_only_in_desktop(self):
        client = app.test_client()
        client.set_cookie(app.config.get("SESSION_COOKIE_NAME", "session"), self.cookie)
        upload = client.post("/documents/upload", data={
            "files": (io.BytesIO(b"QuickRevealFixture synthetic original"), "QuickRevealFixture.txt"),
            "batch_upload": "1",
        })
        self.assertEqual({"ok": True, "stored": 1}, upload.get_json())
        response = client.get("/documents/quick-search/api?q=QuickRevealFixture&type=document")
        hits = response.get_json()["matches"]
        self.assertEqual(1, len(hits))
        document_id = hits[0]["ref"]
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=None if os.getenv("SIMPLEOFFICE_QUICK_REVEAL_BROWSER") else shutil.which("chromium"),
                headless=True, args=["--no-sandbox"],
            )
            try:
                for desktop in (False, True):
                    with self.subTest(desktop=desktop):
                        context = self._context(browser, viewport={"width": 1280, "height": 900})
                        try:
                            if desktop:
                                context.add_init_script("""window.__revealIds = [];
                                window.simpleOfficeDesktop = {desktop: true, revealDocument(id) {
                                  window.__revealIds.push(id); return Promise.resolve({ok: true});
                                }};""")
                            page = context.new_page()
                            page.goto(self.origin + "/documents/quick-search", wait_until="domcontentloaded")
                            page.locator("#quick-search-query").fill("QuickRevealFixture")
                            page.locator("[data-quick-preview-open]").first.click()
                            preview = page.locator("aside[data-quick-preview]")
                            expect(preview.get_by_role("link", name=re.compile("^(Öffnen|Open)$"))).to_be_visible()
                            button = preview.get_by_role("button", name=re.compile("Im Dateimanager anzeigen|Show in file manager"))
                            expect(button).to_have_count(int(desktop))
                            if desktop:
                                button.click()
                                self.assertEqual([document_id], page.evaluate("window.__revealIds"))
                        finally:
                            context.close()
            finally:
                browser.close()

    def test_global_search_shortcut_returns_focus_and_leaves_editor_alone(self):
        settings_store = SettingsStore(self.root)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=None if os.getenv("SIMPLEOFFICE_QUICK_REVEAL_BROWSER") else shutil.which("chromium"),
                headless=True, args=["--no-sandbox"],
            )
            try:
                for enabled in (True, False):
                    with self.subTest(palette_enabled=enabled):
                        settings = settings_store.settings()
                        settings["v3"]["v3.search"] = enabled
                        settings_store.save(settings, "search-browser")
                        context = self._context(browser, viewport={"width": 1280, "height": 900})
                        try:
                            page = context.new_page()
                            page.goto(self.origin + "/documents/quick-search", wait_until="domcontentloaded")
                            search = page.locator("#quick-search-query")
                            opener = search.locator("xpath=ancestor::form").get_by_role("button", name=re.compile("^(Suchen|Search)$"))
                            palette = page.locator("#v3-command-palette")
                            opener.focus()
                            expect(opener).to_be_focused()
                            page.keyboard.press("Control+k")
                            if enabled:
                                expect(palette).to_be_visible()
                                expect(palette.locator("[data-v3-search-input]")).to_be_focused()
                                page.keyboard.press("Escape")
                                expect(palette).to_be_hidden()
                                expect(opener).to_be_focused()
                            else:
                                expect(palette).to_have_count(0)
                                expect(search).to_be_focused()
                            search.focus()
                            page.keyboard.press("/")
                            expect(search).to_have_value("/")
                            expect(search).to_be_focused()
                            expect(palette).to_be_hidden()
                        finally:
                            context.close()
            finally:
                browser.close()

    def test_live_search_keyboard_preview_and_recents(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=shutil.which("chromium"), headless=True, args=["--no-sandbox"],
            )
            try:
                context = self._context(browser, viewport={"width": 1280, "height": 900})
                page = context.new_page()
                errors: list[str] = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(self.origin + "/documents/quick-search", wait_until="domcontentloaded")
                search = page.locator("#quick-search-query")
                search.fill("Live Test")
                page.wait_for_function(
                    "n => document.querySelectorAll('[data-quick-match]:not([hidden])').length >= n",
                    arg=2, timeout=8000,
                )
                self.assertNotIn("?q=", page.url)
                self.assertEqual([], page.locator("[data-quick-list] script").all())
                search.press("ArrowDown")
                active = page.locator("[data-quick-match].quick-card-active")
                self.assertEqual(1, active.count())
                with page.expect_navigation(wait_until="domcontentloaded"):
                    search.press("Enter")
                self.assertIn("/objects/", page.url)
                page.goto(self.origin + "/documents/quick-search", wait_until="domcontentloaded")
                recents = page.locator("[data-quick-recents]")
                self.assertTrue(recents.is_visible())
                self.assertIn("Live Test", recents.inner_text())
                self.assertEqual([], errors)
            finally:
                context.close()
                browser.close()

    def test_preview_opens_without_page_change(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=shutil.which("chromium"), headless=True, args=["--no-sandbox"],
            )
            try:
                context = self._context(
                    browser, viewport={"width": 390, "height": 844},
                    is_mobile=True, has_touch=True,
                )
                page = context.new_page()
                page.goto(self.origin + "/documents/quick-search?q=Live%20Test", wait_until="domcontentloaded")
                card = page.locator("[data-quick-match]").first
                card.click(position={"x": 20, "y": 20})
                preview = page.locator("[data-quick-preview]")
                preview.wait_for(state="visible", timeout=5000)
                self.assertTrue(preview.locator("[data-quick-preview-title]").inner_text().strip())
                page.locator("[data-quick-preview-close]").click()
                self.assertFalse(preview.is_visible())
            finally:
                context.close()
                browser.close()

    def test_mobile_preview_copy_offers_manual_selection_when_clipboard_is_denied(self):
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=shutil.which("chromium"), headless=True, args=["--no-sandbox"],
            )
            context = self._context(
                browser, viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
            )
            try:
                page = context.new_page()
                page.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
                    value: {writeText: () => Promise.reject(new Error('Denied'))}
                });""")
                page.goto(self.origin + "/documents/quick-search", wait_until="domcontentloaded")
                page.locator("#quick-search-query").fill("Live Test Alpha")
                page.locator("[data-quick-preview-open]").click()
                preview = page.locator("[data-quick-preview]")
                copy = preview.get_by_role("button", name=re.compile(r"^(Vorschau kopieren|Copy preview)$"))
                copy.click()
                manual = preview.locator("[data-quick-preview-manual]")
                expect(manual).to_be_visible()
                self.assertTrue(manual.input_value().startswith("Live Test Alpha\n"))
                self.assertTrue(manual.evaluate("el => el.selectionEnd === el.value.length && el.selectionStart === 0"))
                preview.locator("[data-quick-preview-close]").click()
                expect(manual).to_be_hidden()
                expect(manual).to_have_value("")
            finally:
                context.close()
                browser.close()

    def test_metadata_results_clear_without_navigation(self):
        client = app.test_client()
        client.set_cookie(app.config.get("SESSION_COOKIE_NAME", "session"), self.cookie)
        created = client.post("/documents/case-files", data={"title": "ClearFixture"})
        self.assertEqual(303, created.status_code)
        uploaded = client.post("/documents/upload", data={
            "files": (io.BytesIO(b"synthetic original"), "ClearFixture.txt"),
            "batch_upload": "1",
        })
        self.assertEqual({"ok": True, "stored": 1}, uploaded.get_json())
        CalendarStore(self.root).add(
            "ClearFixture", "Synthetic meeting", "2026-12-01T10:00:00", "2026-12-01T11:00:00", "", "search-browser",
        )
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=None if os.getenv("SIMPLEOFFICE_QUICK_REVEAL_BROWSER") else shutil.which("chromium"),
                headless=True, args=["--no-sandbox"],
            )
            try:
                for width, language in ((390, "de"), (1280, "en")):
                    with self.subTest(width=width, language=language):
                        with client.session_transaction() as session:
                            session["simpleoffice_language"] = language
                        cookie = client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
                        self.assertIsNotNone(cookie)
                        self.cookie = cookie.value
                        context = self._context(browser, viewport={"width": width, "height": 900})
                        try:
                            page = context.new_page()
                            page.goto(self.origin + "/documents/quick-search?q=Name%3AClearFixture", wait_until="domcontentloaded")
                            expect(page.locator("html")).to_have_attribute("lang", language)
                            search = page.locator("#quick-search-query")
                            rows = page.locator("[data-quick-match]")
                            expect(rows).to_have_count(3)
                            for kind in ("case", "document", "appointment"):
                                expect(page.locator(f'[data-quick-match="{kind}"]')).to_have_count(1)
                            search.fill("Name:ClearFixtur")
                            expect(rows).to_have_count(3)
                            search.press("ArrowDown")
                            expect(page.locator(".quick-card-active")).to_have_count(1)
                            search.press("Escape")
                            expect(search).to_have_value("")
                            expect(rows).to_have_count(0)
                            expect(page.locator("[data-quick-filters]")).to_be_hidden()
                            original_url = page.url
                            search.press("ArrowDown")
                            search.press("Enter")
                            self.assertEqual(original_url, page.url)
                            expect(rows).to_have_count(0)
                        finally:
                            context.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

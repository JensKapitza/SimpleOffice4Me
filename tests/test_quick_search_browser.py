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

from bs4 import BeautifulSoup
from werkzeug.serving import make_server

from app import app
from app import db as database
from app.calendar_store import CalendarStore
from app.object_store import ObjectStore
from app.password_security import hash_password
from app.settings_store import SettingsStore
from app.todo_store import TodoStore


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
                expect(recents).to_be_visible()
                expect(recents).to_contain_text("Live Test")
                self.assertEqual([], errors)
            finally:
                context.close()
                browser.close()

    def test_collections_same_browser_account_switch_and_revocation(self):
        with app.app_context():
            connection = database.get_db()
            connection.execute(
                "INSERT INTO user(username,password,display_name,is_admin,is_disabled,"
                "auth_version,created_at,updated_at) VALUES (?,?,?,0,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                ("search-other", hash_password("search-other-password"), "Other synthetic tester"),
            )
            connection.commit()
        store = TodoStore(self.root)
        store.add("Private synthetic collection Alpha", "search-browser", {})
        group = store.create_list({"name": "Synthetic shared collection"}, "search-other")
        store.update_list(group["list_id"], {"permissions": {"search-browser": ["read"]}}, "search-other")
        store.add("Revocable synthetic collection Beta", "search-other", {"list_id": group["list_id"]})
        path = self.origin + "/documents/quick-search"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=None if os.getenv("SIMPLEOFFICE_QUICK_REVEAL_BROWSER") else shutil.which("chromium"),
                headless=True, args=["--no-sandbox"],
            )
            try:
                context = self._context(browser, viewport={"width": 390, "height": 850})
                page = context.new_page()
                page.route("**/*", lambda route: route.continue_()
                           if route.request.url.startswith(self.origin + "/") else route.abort())
                page.goto(path, wait_until="domcontentloaded")
                scope_a = page.locator("[data-quick-workspace]").get_attribute("data-quick-collection-scope")
                search = page.locator("#quick-search-query")
                search.fill("Private synthetic collection Alpha")
                own = page.locator('[data-quick-match="task"]').filter(has_text="Private synthetic collection Alpha")
                expect(own).to_have_count(1)
                own.locator("[data-quick-fav]").click()
                with page.expect_navigation(wait_until="domcontentloaded"):
                    own.locator("a[data-quick-open]").first.click()
                page.goto(path, wait_until="domcontentloaded")
                recents = page.locator("[data-quick-recents]")
                favorites = page.locator("[data-quick-favorites]")
                expect(recents).to_contain_text("Private synthetic collection Alpha")
                expect(favorites).to_contain_text("Private synthetic collection Alpha")
                stored = page.evaluate("sessionStorage.getItem('quicksearch.collection.v2')")
                self.assertNotIn("Private synthetic collection Alpha", stored)
                self.assertNotIn("/tasks/", stored)

                independent = context.new_page()
                independent.goto(path, wait_until="domcontentloaded")
                expect(independent.locator("[data-quick-recents]")).to_be_hidden()
                expect(independent.locator("[data-quick-favorites]")).to_be_hidden()
                independent.close()

                search.fill("Revocable synthetic collection Beta")
                shared = page.locator('[data-quick-match="task"]').filter(has_text="Revocable synthetic collection Beta")
                expect(shared).to_have_count(1)
                shared.locator("[data-quick-fav]").click()
                page.goto(path, wait_until="domcontentloaded")
                expect(favorites).to_contain_text("Revocable synthetic collection Beta")
                store.update_list(group["list_id"], {"permissions": {}}, "search-other")
                page.reload(wait_until="domcontentloaded")
                expect(favorites).to_contain_text("Private synthetic collection Alpha")
                expect(favorites).not_to_contain_text("Revocable synthetic collection Beta")

                # Model old browser storage using synthetic data, then switch the
                # actual login in the same tab through the ordinary logout/login.
                page.evaluate("""() => {
                    localStorage.setItem('quicksearch.recent.v1', JSON.stringify([{kind:'document',
                      label:'Legacy synthetic private title',url:'/legacy-fixture'}]));
                    localStorage.setItem('quicksearch.fav.v1', JSON.stringify([{kind:'document',
                      label:'Legacy synthetic favorite',url:'/legacy-fixture'}]));
                }""")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator('form[action="/auth/logout"]').first.evaluate("form => form.requestSubmit()")
                page.goto(self.origin + "/auth/login", wait_until="domcontentloaded")
                user = page.locator('input[name="username"]')
                user.fill("search-other")
                page.locator('input[name="password"]').fill("search-other-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                page.goto(path, wait_until="domcontentloaded")
                scope_b = page.locator("[data-quick-workspace]").get_attribute("data-quick-collection-scope")
                self.assertNotEqual(scope_a, scope_b)
                expect(recents).to_be_hidden()
                expect(favorites).to_be_hidden()
                expect(recents).not_to_contain_text("Private synthetic collection Alpha")
                expect(favorites).not_to_contain_text("Legacy synthetic")
                self.assertIsNone(page.evaluate("localStorage.getItem('quicksearch.recent.v1')"))
                self.assertIsNone(page.evaluate("localStorage.getItem('quicksearch.fav.v1')"))
                self.assertNotIn("Private synthetic collection Alpha", page.evaluate("sessionStorage.getItem('quicksearch.collection.v2')"))
                search.fill("Revocable synthetic collection Beta")
                expect(page.locator('[data-quick-match="task"]').filter(has_text="Revocable synthetic collection Beta")).to_have_count(1)
            finally:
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
                            collection_note = (
                                "Akten und Rechnungen sind noch nicht in Sammlungen verfügbar"
                                if language == "de" else "Cases and invoices cannot be collected yet"
                            )
                            expect(page.locator("[data-quick-collection-note]")).to_contain_text(collection_note)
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

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_QUICK_ESCAPE_BROWSER") == "1", "Typed quick-search Escape Chromium gate")
    def test_metadata_preview_escape_keeps_focus_and_next_typing(self):
        client = self._seed_clear_fixture()
        for query in ("Name:ClearFixture", "Name:ClearFixtur"):
            response = client.get("/documents/quick-search/api", query_string={"q": query})
            self.assertEqual(200, response.status_code)
            matches = response.get_json()["matches"]
            self.assertEqual(2, len(matches))
            self.assertEqual({"document", "appointment"}, {match["kind"] for match in matches})
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None,
                headless=True, args=["--no-sandbox"],
            )
            try:
                for width, language in ((390, "de"), (1280, "en")):
                    with self.subTest(width=width, language=language):
                        self.assertEqual(302, client.post("/auth/language", data={"language": language}).status_code)
                        name = app.config.get("SESSION_COOKIE_NAME", "session")
                        cookie = client.get_cookie(name)
                        self.assertIsNotNone(cookie)
                        with browser.new_context(viewport={"width": width, "height": 900}, service_workers="block") as context:
                            context.route("**/*", lambda route: route.continue_()
                                          if route.request.url.startswith(self.origin + "/") else route.abort())
                            context.add_cookies([{"name": name, "value": cookie.value, "url": self.origin}])
                            page = context.new_page()
                            page.bring_to_front()
                            original_url = self.origin + "/documents/quick-search?q=Name%3AClearFixture"
                            page.goto(original_url, wait_until="load")
                            expect(page.locator("html")).to_have_attribute("lang", language)
                            self.assertEqual(original_url, page.url)
                            search = page.locator("#quick-search-query")
                            rows = page.locator("[data-quick-match]")
                            expect(rows).to_have_count(2)
                            preview = page.locator("aside[data-quick-preview]")
                            expect(preview).to_have_count(1)
                            button = page.locator('[data-quick-match="document"] [data-quick-preview-open]')
                            button.focus()
                            expect(button).to_be_focused()
                            page.keyboard.press("Enter")
                            expect(preview).to_be_visible()
                            expect(preview.locator("[data-quick-preview-actions] a").first).to_be_visible()
                            # Deliberately return to the search field before Escape.
                            # No input-specific press/focus is used between the two
                            # Escapes and subsequent typing: blur cannot be hidden.
                            search.focus()
                            expect(search).to_be_focused()
                            page.keyboard.press("Escape")
                            expect(preview).to_be_hidden()
                            expect(search).to_be_focused()
                            expect(search).to_have_value("Name:ClearFixture")
                            expect(rows).to_have_count(2)
                            self.assertEqual(original_url, page.url)
                            page.keyboard.press("Escape")
                            expect(search).to_be_focused()
                            expect(search).to_have_value("")
                            expect(rows).to_have_count(0)
                            expect(page.locator("[data-quick-filters]")).to_be_hidden()
                            self.assertEqual(original_url, page.url)
                            page.keyboard.type("Name:ClearFixtur")
                            expect(search).to_be_focused()
                            expect(search).to_have_value("Name:ClearFixtur")
                            expect(rows).to_have_count(2)
                            for kind in ("document", "appointment"):
                                expect(page.locator(f'[data-quick-match="{kind}"]')).to_have_count(1)
                            self.assertEqual(original_url, page.url)
            finally:
                browser.close()

    def _seed_clear_fixture(self):
        client = app.test_client()
        client.set_cookie(app.config.get("SESSION_COOKIE_NAME", "session"), self.cookie)
        uploaded = client.post("/documents/upload", data={
            "files": (io.BytesIO(b"synthetic original"), "ClearFixture.txt"),
            "batch_upload": "1",
        })
        self.assertEqual({"ok": True, "stored": 1}, uploaded.get_json())
        CalendarStore(self.root).add(
            "ClearFixture", "Synthetic calendar fixture", "2026-12-01T10:00:00", "2026-12-01T11:00:00", "", "search-browser",
        )
        for query in ("ClearFixture", "ClearFixtur"):
            response = client.get("/documents/quick-search/api", query_string={"q": query})
            self.assertEqual(200, response.status_code)
            matches = response.get_json()["matches"]
            self.assertEqual(2, len(matches))
            self.assertEqual({"document", "appointment"}, {match["kind"] for match in matches})
        return client

    def test_clear_fixture_search_api(self):
        client = self._seed_clear_fixture()
        for language in ("de", "en"):
            with self.subTest(language=language):
                self.assertEqual(302, client.post("/auth/language", data={"language": language}).status_code)
                page = client.get("/documents/quick-search", query_string={"q": "ClearFixture", "view": "results"})
                self.assertEqual(200, page.status_code)
                body = page.get_data(as_text=True)
                self.assertIn(f'data-quick-lang="{language}"', body)
                self.assertEqual(["document", "appointment"], sorted(
                    re.findall(r'data-quick-match="([^"]+)"', body), reverse=True))
                typed = client.get("/documents/quick-search", query_string={"q": "Name:ClearFixture"})
                self.assertEqual(200, typed.status_code)
                self.assertEqual("private, no-store", typed.headers["Cache-Control"])
                rows = BeautifulSoup(typed.data, "html.parser").select("article[data-quick-match]")
                self.assertEqual(2, len(rows))
                self.assertEqual({"document", "appointment"}, {row["data-quick-match"] for row in rows})
                for row in rows:
                    buttons = row.select("button[data-quick-preview-open]")
                    self.assertEqual(1, len(buttons))
                    self.assertTrue(buttons[0].has_attr("hidden"))
                    preview = client.get("/documents/quick-search/preview", query_string={
                        "kind": row["data-quick-match"], "id": row["data-quick-ref"],
                    })
                    self.assertEqual(200, preview.status_code)
                    self.assertEqual("private, no-store", preview.headers["Cache-Control"])
                    self.assertEqual(row.select_one("a[data-quick-open]")["href"], preview.get_json()["url"])

    def test_previous_results_clear_without_navigation(self):
        client = self._seed_clear_fixture()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=None if os.getenv("SIMPLEOFFICE_QUICK_REVEAL_BROWSER") else shutil.which("chromium"),
                headless=True, args=["--no-sandbox"],
            )
            try:
                for width, language in ((390, "de"), (1280, "en")):
                    with self.subTest(width=width, language=language):
                        self.assertEqual(302, client.post("/auth/language", data={"language": language}).status_code)
                        name = app.config.get("SESSION_COOKIE_NAME", "session")
                        cookie = client.get_cookie(name)
                        self.assertIsNotNone(cookie)
                        context = browser.new_context(viewport={"width": width, "height": 900})
                        try:
                            context.add_cookies([{"name": name, "value": cookie.value, "url": self.origin}])
                            page = context.new_page()
                            page.goto(self.origin + "/documents/quick-search?q=ClearFixture&view=results", wait_until="domcontentloaded")
                            expect(page.locator("[data-quick-workspace]")).to_have_attribute("data-quick-lang", language)
                            search = page.locator("#quick-search-query")
                            rows = page.locator("[data-quick-match]")
                            expect(rows).to_have_count(2)
                            for kind in ("document", "appointment"):
                                expect(page.locator(f'[data-quick-match="{kind}"]')).to_have_count(1)
                            search.fill("ClearFixtur")
                            expect(rows).to_have_count(2)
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
                            search.fill("X")
                            search.press("Enter")
                            expect(search).to_have_value("X")
                            self.assertEqual(original_url, page.url)
                            expect(rows).to_have_count(0)
                        finally:
                            context.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

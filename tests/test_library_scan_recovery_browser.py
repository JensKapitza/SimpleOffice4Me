"""Chromium focus recovery on the real authenticated library page with synthetic responses."""
import os
import threading
import unittest

from werkzeug.serving import make_server

from app import app
from app.library.store import LibraryStore
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_inventory_intake_browser import sync_playwright


class LibraryScanRecoveryBrowserTests(PublicHttpTestCase):
    @classmethod
    def setUpClass(cls):
        if os.getenv("SIMPLEOFFICE_INTAKE_BROWSER_REQUIRED") != "1":
            raise unittest.SkipTest("Set SIMPLEOFFICE_INTAKE_BROWSER_REQUIRED=1 for the Chromium gate")
        if sync_playwright is None:
            raise RuntimeError("Chromium and Playwright required")

    def test_mobile_german_recovery(self):
        self._check_recovery(390, "de")

    def test_desktop_english_recovery(self):
        self._check_recovery(1280, "en")

    def test_mobile_german_missing_replay_focus(self):
        self._check_missing_replay_focus(390, "de")

    def test_desktop_english_missing_replay_focus(self):
        self._check_missing_replay_focus(1280, "en")

    def _check_missing_replay_focus(self, width, language):
        from playwright.sync_api import expect
        from urllib.parse import parse_qs, urlsplit

        shelf = LibraryStore(app.config["DOCUMENT_ROOT"]).create_location("ACK fixture shelf", "owner")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        seen = []

        def intercept(route):
            request = route.request
            if not request.url.startswith(origin + "/"):
                return route.abort()
            if request.url == origin + "/library/assign" and request.method == "POST":
                # Deliberately replay this exact synthetic POST once at the real server.
                first = route.fetch(max_redirects=0)
                second = route.fetch(max_redirects=0)
                seen.extend([(first.status, first.json()), (second.status, second.json())])
                return route.fulfill(response=second)
            return route.continue_()

        with sync_playwright() as playwright:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            engine = {"executable_path": configured} if configured else {"channel": "chromium"}
            browser = playwright.chromium.launch(headless=True, **engine)
            context = browser.new_context(viewport={"width": width, "height": 844},
                                          is_mobile=width == 390, has_touch=width == 390,
                                          service_workers="block")
            try:
                page = context.new_page()
                page.route("**/*", intercept)
                page.goto(origin + "/auth/login")
                select_language = page.locator(f'form[action="/auth/language"] button[value="{language}"]')
                if select_language.is_enabled():
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        select_language.click()
                username = page.locator('input[name="username"]')
                username.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=username).locator('button[type="submit"]').click()
                page.goto(origin + "/library#bulk-scan", wait_until="domcontentloaded")
                expect(page.locator("html")).to_have_attribute("lang", language)
                location = page.locator("#bulk-location")
                expect(location).to_be_enabled()
                location.select_option(shelf["location_id"])
                page.locator("#bulk-session-start").click()
                book = page.locator("#bulk-book-code")
                expect(book).to_be_enabled()
                missing = "9780000000000"
                book.fill(missing)
                book.press("Enter")
                link = page.locator("#bulk-status a")
                expect(link).to_be_visible()
                expect(link).to_be_focused()
                expect(link).to_contain_text("Jetzt Buch erfassen" if language == "de" else "Capture the book now")
                self.assertEqual([missing], parse_qs(urlsplit(link.get_attribute("href")).query)["barcode"])
                self.assertEqual([404, 404], [status for status, _ in seen])
                self.assertFalse(seen[0][1].get("replayed", False))
                self.assertTrue(seen[1][1]["replayed"])
                self.assertEqual(seen[0][1]["capture_url"], seen[1][1]["capture_url"])
                self.assertEqual(1, seen[1][1]["scan_session"]["total"])
                self.assertEqual(1, seen[1][1]["scan_session"]["missing"])
                expect(book).to_have_value(missing)
                page.keyboard.press("Shift+Tab")
                page.keyboard.press("Tab")
                expect(link).to_be_focused()
            finally:
                context.close()
                browser.close()

    def _check_recovery(self, width, language):
        from playwright.sync_api import expect

        shelf = LibraryStore(app.config["DOCUMENT_ROOT"]).create_location("Synthetic shelf", "owner")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        state = {"initial_reads": 0, "initial_posts": 0, "fail_pause": False, "reads": 0, "posts": 0, "assignments": 0}

        def intercept(route):
            request = route.request
            if not request.url.startswith(origin + "/"):
                return route.abort()
            if request.url == origin + "/library/assign":
                state["assignments"] += 1
            if request.url == origin + "/library/scan-session" and state["initial_reads"] < 2:
                if request.method == "POST":
                    state["initial_posts"] += 1
                    return route.fulfill(status=503, content_type="application/json", body="{}")
                state["initial_reads"] += 1
                if state["initial_reads"] == 1:
                    return route.fulfill(status=503, content_type="application/json", body="{}")
            if request.url == origin + "/library/scan-session" and state["fail_pause"]:
                if request.method == "POST":
                    state["posts"] += 1
                    return route.fulfill(status=503, content_type="application/json", body="{}")
                state["reads"] += 1
                if state["reads"] <= 2:
                    return route.fulfill(status=503, content_type="application/json", body="{}")
            return route.continue_()

        with sync_playwright() as playwright:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            engine = {"executable_path": configured} if configured else {"channel": "chromium"}
            browser = playwright.chromium.launch(headless=True, **engine)
            context = browser.new_context(viewport={"width": width, "height": 844},
                                          is_mobile=width == 390, has_touch=width == 390,
                                          service_workers="block")
            page = context.new_page()
            page.route("**/*", intercept)
            page.goto(origin + "/auth/login")
            select_language = page.locator(f'form[action="/auth/language"] button[value="{language}"]')
            if select_language.is_enabled():
                with page.expect_navigation(wait_until="domcontentloaded"):
                    select_language.click()
            username = page.locator('input[name="username"]')
            username.fill("owner")
            page.locator('input[name="password"]').fill("test-only-api-password")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.locator("form").filter(has=username).locator('button[type="submit"]').click()
            page.goto(origin + "/library#bulk-scan", wait_until="domcontentloaded")
            expect(page.locator("html")).to_have_attribute("lang", language)
            location = page.locator("#bulk-location")
            recovery = page.locator("#bulk-session-recovery")
            book = page.locator("#bulk-book-code")
            start = page.locator("#bulk-session-start")
            expect(recovery).to_be_visible()
            expect(location).to_be_disabled()
            expect(book).to_be_disabled()
            expect(start).to_be_disabled()
            self.assertEqual(0, state["initial_posts"])
            recovery.focus()
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Tab")
            expect(recovery).to_be_focused()
            page.keyboard.press("Enter")
            expect(recovery).to_be_hidden()
            expect(location).to_be_enabled()
            next_focus = start if location.input_value() else location
            expect(next_focus).to_be_focused()
            expect(page.locator("#bulk-session-status")).not_to_contain_text(
                "vorherige Aktion" if language == "de" else "previous action")
            self.assertEqual(2, state["initial_reads"])
            self.assertEqual(0, state["initial_posts"])
            location.select_option(shelf["location_id"])
            page.locator("#bulk-session-start").click()
            book = page.locator("#bulk-book-code")
            expect(book).to_be_enabled()
            book.fill("9780306406157")
            state["fail_pause"] = True
            page.locator("#bulk-session-pause").click()
            recovery = page.locator("#bulk-session-recovery")
            expect(recovery).to_be_visible()
            expect(book).to_be_disabled()
            expect(recovery).to_have_text("Sitzungsstatus prüfen" if language == "de" else "Check session status")
            recovery.focus()
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Tab")
            expect(recovery).to_be_focused()
            page.keyboard.press("Enter")
            expect(recovery).to_be_visible()
            expect(recovery).to_be_focused()
            self.assertEqual(2, state["reads"])
            page.keyboard.press("Enter")
            expect(book).to_be_enabled()
            expect(book).to_be_focused()
            expect(book).to_have_value("9780306406157")
            expect(recovery).to_be_hidden()
            self.assertEqual({"initial_reads": 2, "initial_posts": 0, "fail_pause": True, "reads": 3, "posts": 1, "assignments": 0}, state)
            context.close()
            browser.close()

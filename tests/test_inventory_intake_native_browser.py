"""Signed-in mixed intake in Chromium with a fake Android MessagePort; no camera."""
from __future__ import annotations

import os
import threading
import unittest
import uuid

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

from werkzeug.serving import make_server

from app import app
from tests.http_api_fixture import PublicHttpTestCase


PATH = "/inventory/capture/intake"
BOOK = "9780140328721"
UPC = "036000291452"
INSTALL_FIXTURE = """
() => {
    const fixture = new MessageChannel();
    window.nativeTestPort = fixture.port1;
    window.nativeTestRequests = [];
    fixture.port1.onmessage = ({data}) => {
        if (data.startsWith("scan:")) window.nativeTestRequests.push(data);
    };
    window.postMessage("simpleoffice:intake-barcode/v1", location.origin, [fixture.port2]);
}
"""


class InventoryIntakeNativeBrowserTests(PublicHttpTestCase):
    @classmethod
    def setUpClass(cls):
        if os.getenv("SIMPLEOFFICE_INTAKE_BROWSER_REQUIRED") != "1":
            raise unittest.SkipTest("Run with SIMPLEOFFICE_INTAKE_BROWSER_REQUIRED=1")
        if sync_playwright is None:
            raise RuntimeError("Playwright and Chromium are required.")

    def setUp(self):
        super().setUp()
        response = self.client.post("/documents/settings/language", data={"language": "de"},
                                    headers=self._csrf_headers(self.client, PATH))
        self.assertEqual(302, response.status_code)
        self.server = make_server("127.0.0.1", 0, app, threaded=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def _stop(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    @staticmethod
    def _start(page, count):
        page.locator("[data-intake-native-scan]").tap()
        page.wait_for_function("count => window.nativeTestRequests.length === count", arg=count)
        return page.evaluate("window.nativeTestRequests.at(-1).slice(5)")

    @staticmethod
    def _reply(page, scan_id, state, code=""):
        page.evaluate("msg => window.nativeTestPort.postMessage(msg)", f"{scan_id}:{state}:{code}")

    def test_native_scan_persists_private_cards_and_retries_without_duplicates(self):
        with sync_playwright() as playwright:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            options = {"executable_path": configured} if configured else {"channel": "chromium"}
            browser = playwright.chromium.launch(chromium_sandbox=True, **options)
            context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True,
                                          is_mobile=True, service_workers="block")
            session = self.client.get_cookie(app.config["SESSION_COOKIE_NAME"])
            context.add_cookies([{"name": session.key, "value": session.value, "url": self.origin}])
            page = context.new_page()
            unexpected, mutations, errors = [], [], []
            lost_ack, stalled = [], []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def route_request(route):
                req = route.request
                if not req.url.startswith(self.origin + "/"):
                    unexpected.append(req.url)
                    route.abort()
                    return
                if req.method != "GET":
                    mutations.append((req.method, req.url))
                    if req.url == self.origin + PATH:
                        if len(mutations) == 1:
                            lost_ack.append(route.fetch().status)
                            stalled.append(route)  # Do not settle the browser response yet.
                            return
                        if len(mutations) == 3:
                            route.abort()  # The second deliberate scan never reaches Flask.
                            return
                route.continue_()

            page.route("**/*", route_request)
            page.goto(self.origin + PATH, wait_until="domcontentloaded")
            form = page.locator("#intake-capture")
            barcode = form.locator("#intake-barcode")
            button = form.get_by_role("button", name="Barcode scannen")
            status = form.locator("[data-intake-native-scan-status]")
            expect(form).to_be_visible()
            expect(page.locator("[data-intake-native-scan]")).to_be_hidden()
            page.evaluate(INSTALL_FIXTURE)
            expect(button).to_be_visible()
            expect(form.locator("[data-intake-native-scan-help]")).to_contain_text("ein Foto wählen")
            page.evaluate("document.querySelector('[data-intake-native-scan]').click()")
            self.assertEqual([], page.evaluate("window.nativeTestRequests"))

            stale = self._start(page, 1)
            barcode.fill(UPC)
            barcode.fill("")  # Returning to the starting text is still an edit.
            self._reply(page, stale, "ok", BOOK)
            expect(status).to_contain_text("Eingabe geändert")
            expect(barcode).to_have_value("")

            scan_id = self._start(page, 2)
            self._reply(page, stale, "ok", BOOK)
            expect(button).to_be_disabled()
            self._reply(page, scan_id, "ok", "9780140328722")
            expect(status).to_contain_text("Kein unterstützter Barcode")
            expect(barcode).to_have_value("")

            scan_id = self._start(page, 3)
            self._reply(page, scan_id, "cancelled")
            expect(status).to_contain_text("abgebrochen")
            expect(status).to_contain_text("ein Foto wählen")
            expect(barcode).to_have_value("")

            scan_id = self._start(page, 4)
            self._reply(page, scan_id, "unavailable")
            expect(status).to_contain_text("Android-Scanner nicht verfügbar")
            expect(status).to_contain_text("ein Foto wählen")
            expect(barcode).to_have_value("")

            scan_id = self._start(page, 5)
            page.evaluate("location.hash = 'erfasste-entwuerfe'")
            self._reply(page, scan_id, "ok", BOOK)
            expect(button).to_be_enabled()
            expect(barcode).to_have_value("")

            scan_id = self._start(page, 6)
            page.evaluate("const form = document.querySelector('#intake-capture'); form.replaceWith(form.cloneNode(true))")
            self._reply(page, scan_id, "ok", BOOK)
            expect(barcode).to_have_value("")
            self.assertEqual([], mutations)

            page.reload(wait_until="domcontentloaded")
            expect(page.locator("[data-intake-native-scan]")).to_be_hidden()
            page.evaluate(INSTALL_FIXTURE)
            next_scan = self._start(page, 1)
            self.assertNotEqual(scan_id, next_scan)
            self._reply(page, scan_id, "ok", BOOK)
            expect(button).to_be_disabled()
            self._reply(page, next_scan, "ok", UPC)
            pending = page.locator("#intake-pending")
            expect(pending.locator("[data-intake-pending-barcode] code")).to_have_text(UPC)
            expect(pending.get_by_role("status")).to_contain_text("Speicherung nicht bestätigt", timeout=12000)
            self.assertEqual(1, len(stalled))
            retry = form.get_by_role("button", name="Scan erneut speichern")
            expect(retry).to_be_enabled()
            expect(button).to_be_disabled()
            expect(barcode).not_to_be_editable()
            expect(form.locator("#intake-photo")).to_be_disabled()
            self.assertEqual([201], lost_ack)
            expect(page.locator("article[id^=draft-]")).to_have_count(0)

            # The first POST reached the store. This sends the same capture token,
            # loading the existing draft instead of creating a copy.
            # The hash changes before the full reload. Wait for the new document's
            # deferred scripts before announcing its (document-scoped) port.
            with page.expect_event("domcontentloaded"):
                retry.tap()
            drafts = page.locator("article[id^=draft-]")
            expect(drafts).to_have_count(1)
            first_id = drafts.first.get_attribute("id")
            expect(drafts.first.locator("input[name=barcode]")).to_have_value(UPC)
            expect(page.locator("[data-intake-native-scan]")).to_be_hidden()
            unsaved_title = drafts.first.locator("input[name=title]")
            original_title = unsaved_title.input_value()
            unsaved_title.fill("Noch nicht gespeicherter Titel")
            page.evaluate(INSTALL_FIXTURE)
            expect(button).to_be_visible()
            self._reply(page, self._start(page, 1), "ok", UPC)
            expect(pending.get_by_role("status")).to_contain_text("Speicherung nicht bestätigt")
            expect(drafts).to_have_count(1)
            expect(retry).to_be_enabled()
            retry.tap()
            expect(pending.get_by_role("status")).to_contain_text("Andere Entwürfe enthalten noch ungespeicherte Änderungen.")
            expect(pending.get_by_role("button", name="Gespeicherten Entwurf öffnen")).to_be_visible()
            expect(drafts).to_have_count(2)
            expect(unsaved_title).to_have_value("Noch nicht gespeicherter Titel")
            before_reload = page.url
            page.evaluate("window.sameIntakePage = true")
            pending.get_by_role("button", name="Gespeicherten Entwurf öffnen").tap()
            expect(drafts.last.locator("h3")).to_be_focused()
            expect(drafts.last.locator("input[name=barcode]")).to_have_value(UPC)
            expect(drafts.last.locator("input[name=title]")).to_be_editable()
            self.assertEqual(page.url, before_reload)
            expect(unsaved_title).to_have_value("Noch nicht gespeicherter Titel")
            expect(button).to_be_enabled()
            expect(pending.locator("[data-intake-tab-count]")).to_contain_text("1 bestätigter Entwurf")

            # A new scan succeeds on the same document. Keep both intentional
            # copies of the original barcode and save the third with its own code.
            self._reply(page, self._start(page, 2), "ok", BOOK)
            expect(pending.get_by_role("status")).to_contain_text("Du kannst direkt weiterscannen")
            expect(pending.locator("[data-intake-tab-count]")).to_contain_text("2 bestätigte Entwürfe")
            expect(unsaved_title).to_have_value("Noch nicht gespeicherter Titel")
            expect(drafts).to_have_count(3)
            self.assertEqual(page.url, before_reload)
            self.assertTrue(page.evaluate("window.sameIntakePage"))
            expect(drafts.last.locator("input[name=barcode]")).to_have_value(BOOK)
            search = page.locator("#intake-draft-search")
            search.fill(BOOK)
            expect(drafts.nth(0)).to_be_hidden()
            expect(drafts.nth(1)).to_be_hidden()
            expect(drafts.nth(2)).to_be_visible()
            expect(search).to_be_focused()
            search.fill(UPC)
            expect(drafts.nth(0)).to_be_visible()
            expect(drafts.nth(1)).to_be_visible()
            expect(drafts.nth(2)).to_be_hidden()
            search.fill("")
            expect(unsaved_title).to_have_value("Noch nicht gespeicherter Titel")
            unsaved_title.fill(original_title)
            page.reload(wait_until="domcontentloaded")
            expect(drafts).to_have_count(3)
            self.assertIn(first_id, [card.get_attribute("id") for card in drafts.all()])
            for card in drafts.all():
                expect(card).to_contain_text("In Prüfung")
            self.assertCountEqual(
                [UPC, UPC, BOOK],
                [card.locator("input[name=barcode]").input_value() for card in drafts.all()],
            )
            self.assertEqual(mutations, [("POST", self.origin + PATH)] * 5)
            self.assertEqual([], unexpected)
            self.assertEqual([], errors)
            context.close()
            browser.close()

    def test_english_card_is_localized_without_reloading_other_edits(self):
        headers = self._csrf_headers(self.client, PATH)
        changed = self.client.post("/documents/settings/language", data={"language": "en"}, headers=headers)
        self.assertEqual(302, changed.status_code)
        title = "Die Rückkehr in das Haus"
        seed = self.client.post(PATH, data={"capture_token": uuid.uuid4().hex, "title": title, "barcode": UPC},
                                headers={**self._csrf_headers(self.client, PATH), "Accept": "application/json"})
        self.assertEqual(201, seed.status_code)
        with sync_playwright() as playwright:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            options = {"executable_path": configured} if configured else {"channel": "chromium"}
            browser = playwright.chromium.launch(chromium_sandbox=True, **options)
            context = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True,
                                          is_mobile=True, service_workers="block")
            session = self.client.get_cookie(app.config["SESSION_COOKIE_NAME"])
            context.add_cookies([{"name": session.key, "value": session.value, "url": self.origin}])
            page = context.new_page()
            writes = []
            page.on("request", lambda request: writes.append(request.url) if request.method == "POST" else None)

            def same_origin(route):
                if route.request.url.startswith(self.origin + "/"):
                    route.continue_()
                else:
                    route.abort()

            page.route("**/*", same_origin)
            try:
                page.goto(self.origin + PATH, wait_until="domcontentloaded")
                cards = page.locator("article[id^=draft-]")
                expect(cards).to_have_count(1)
                expect(cards.first.locator("[data-intake-card-title]")).to_contain_text(title)
                edit = cards.first.locator("input[name=title]")
                edit.fill("Noch nicht gespeichert")
                page.evaluate("window.sameIntakePage = true")
                page.evaluate(INSTALL_FIXTURE)
                first_scan = self._start(page, 1)
                self._reply(page, first_scan, "ok", BOOK)
                expect(cards).to_have_count(2)
                self.assertTrue(page.evaluate("window.sameIntakePage"))
                expect(edit).to_have_value("Noch nicht gespeichert")
                pending = page.locator("#intake-pending")
                expect(pending.get_by_role("status")).to_contain_text("Private draft saved")
                expect(pending.get_by_role("button", name="Open saved draft")).to_be_visible()

                new = cards.last
                expect(new.locator("[data-intake-state]")).to_have_text("In review")
                expect(new.get_by_role("button", name="Save locally as a new item")).to_be_visible()
                expect(new.locator("input[name=barcode]")).to_have_value(BOOK)
                expect(page.locator("article[data-intake-draft-state=confirmed]")).to_have_count(0)
                self.assertEqual([self.origin + PATH], writes)

                # A confirmed private draft frees a new capture without reloading.
                expect(page.locator("[data-intake-native-scan]")).to_be_enabled()
                second_scan = self._start(page, 2)
                self.assertNotEqual(first_scan, second_scan)
                self._reply(page, second_scan, "ok", UPC)
                expect(cards).to_have_count(3)
                expect(pending.get_by_role("status")).to_contain_text("Private draft saved")
                expect(pending.locator("[data-intake-tab-count]")).to_contain_text("2 confirmed drafts")
                self.assertTrue(page.evaluate("window.sameIntakePage"))
                expect(edit).to_have_value("Noch nicht gespeichert")
                expect(cards.last.locator("input[name=barcode]")).to_have_value(UPC)
                self.assertEqual(3, len({card.get_attribute("id") for card in cards.all()}))

                search = page.locator("#intake-draft-search")
                search.fill(BOOK)
                expect(cards.first).to_be_hidden()
                expect(cards.nth(1)).to_be_visible()
                expect(cards.last).to_be_hidden()
                expect(search).to_be_focused()
                search.fill(UPC)
                expect(cards.first).to_be_visible()
                expect(cards.nth(1)).to_be_hidden()
                expect(cards.last).to_be_visible()
                search.fill("")
                expect(edit).to_have_value("Noch nicht gespeichert")
                expect(page.locator("article[data-intake-draft-state=confirmed]")).to_have_count(0)
                self.assertEqual([self.origin + PATH] * 2, writes)
                # Compare the same saved cards after reload, without losing edits
                # as part of the production flow under test.
                edit.fill(title)
                page.reload(wait_until="domcontentloaded")
                expect(cards).to_have_count(3)
                for card in cards.all():
                    expect(card.locator("[data-intake-state]")).to_have_text("In review")
                expect(cards.first.locator("[data-intake-card-title]")).to_contain_text(title)
            finally:
                context.close()
                browser.close()

    def test_language_choice_waits_for_an_inflight_inventory_draft(self):
        with sync_playwright() as playwright:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            options = {"executable_path": configured} if configured else {"channel": "chromium"}
            browser = playwright.chromium.launch(chromium_sandbox=True, **options)
            session = self.client.get_cookie(app.config["SESSION_COOKIE_NAME"])
            intake_url = self.origin + PATH
            language_url = self.origin + "/documents/settings/language"
            for width in (390, 1280):
                with self.subTest(width=width), browser.new_context(
                    viewport={"width": width, "height": 844}, service_workers="block",
                ) as context:
                    change = self.client.post("/documents/settings/language", data={"language": "de"},
                                              headers=self._csrf_headers(self.client, PATH))
                    self.assertEqual(302, change.status_code)
                    context.add_cookies([{"name": session.key, "value": session.value, "url": self.origin}])
                    page = context.new_page()
                    pending, writes = [], []

                    def hold_intake(route):
                        if route.request.method == "POST":
                            pending.append(route)
                        else:
                            route.continue_()

                    def count_writes(request):
                        if request.method == "POST" and request.url in {intake_url, language_url}:
                            writes.append(request.url)

                    page.route(intake_url, hold_intake)
                    page.on("request", count_writes)
                    page.goto(intake_url, wait_until="domcontentloaded")
                    start_count = page.locator("article[id^=draft-]").count()
                    form = page.locator("#intake-capture")
                    form.locator("#intake-barcode").fill(BOOK if width == 390 else UPC)
                    page.evaluate("window.originalIntakePage = true")
                    try:
                        with page.expect_request(lambda r: r.url == intake_url and r.method == "POST"):
                            form.get_by_role("button", name="Privaten Entwurf anlegen").press("Enter")
                        expect(form).to_have_attribute("data-so-async-save", "1")
                        nav_toggle = page.locator('button[aria-controls="main-navigation"]')
                        if nav_toggle.is_visible() and nav_toggle.get_attribute("aria-expanded") != "true":
                            nav_toggle.press("Enter")
                        langform = page.locator("form[data-interface-language-change]")
                        langform.locator('select[name="language"]').select_option("en")
                        apply = langform.get_by_role("button", name="Übernehmen", exact=True)
                        apply.press("Enter")
                        saving_hint = langform.locator("[data-interface-language-saving]")
                        expect(saving_hint).to_contain_text("Warte auf die Bestätigung")
                        expect(saving_hint).to_be_visible()
                        expect(langform.locator("[data-interface-language-pending]")).to_be_hidden()
                        expect(apply).to_be_focused()
                        expect(page.locator("html")).to_have_attribute("lang", "de")
                        self.assertTrue(page.evaluate("window.originalIntakePage"))
                        self.assertEqual([intake_url], writes)
                        self.assertEqual(1, len(pending))
                        # Saving first changes the URL fragment, then reloads the document.
                        # A same-document navigation is not proof deferred handlers are ready.
                        before_reload = page.evaluate("performance.timeOrigin")
                        route = pending.pop()
                        response = route.fetch()
                        route.fulfill(response=response)
                        self.assertEqual(201, response.status)
                        page.wait_for_function(
                            """before => performance.timeOrigin !== before &&
                                location.pathname === "/inventory/capture/intake" &&
                                performance.getEntriesByType("navigation")[0]
                                    ?.domContentLoadedEventEnd > 0""",
                            arg=before_reload,
                        )
                        expect(page.locator("article[id^=draft-]")).to_have_count(start_count + 1)
                        expect(page.locator("html")).to_have_attribute("lang", "de")
                        if nav_toggle.is_visible() and nav_toggle.get_attribute("aria-expanded") != "true":
                            nav_toggle.press("Enter")
                        langform.locator('select[name="language"]').select_option("en")
                        with page.expect_response(
                            lambda response: response.url == language_url and response.request.method == "POST"
                        ) as changed:
                            apply.press("Enter")
                        self.assertEqual(204, changed.value.status)
                        expect(page.locator("html")).to_have_attribute("lang", "en")
                        self.assertEqual(intake_url, page.url.split("#", 1)[0])
                        expect(page.locator("article[id^=draft-]")).to_have_count(start_count + 1)
                        self.assertEqual([intake_url, language_url], writes)
                    finally:
                        for route in pending:
                            route.abort()
            browser.close()

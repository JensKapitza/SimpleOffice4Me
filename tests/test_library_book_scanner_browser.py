"""Real browser acceptance for sharing the freshly downloaded PDF in-place."""

from contextlib import contextmanager
import os
import threading
import unittest

from werkzeug.serving import make_server

from app import app
from app.federation_store import FederationStore
from app.library.book_scan_shares import Shares
from app.object_store import ObjectStore
from tests import test_inventory_intake_browser as browser_fixture
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_library_migration_csv import BOOKS
from tools.smoke_book_scans import image_file


class BookScannerBrowserTests(PublicHttpTestCase):
    @classmethod
    def setUpClass(cls):
        if os.getenv("SIMPLEOFFICE_INTAKE_BROWSER_REQUIRED") != "1":
            raise unittest.SkipTest("Set SIMPLEOFFICE_INTAKE_BROWSER_REQUIRED=1 for the Chromium gate")
        if browser_fixture.sync_playwright is None:
            raise RuntimeError("Use the project's [test,web-export] extras and Playwright Chromium.")

    @staticmethod
    @contextmanager
    def _finish_owned_scan_fixture(sessions, session_id):
        try:
            yield
        finally:
            current = sessions.get("owner")
            if current and current["session_id"] == session_id:
                sessions.transition("owner", "finish")

    def test_shared_isbn_pending_copy_choice_preserves_next_input(self):
        from playwright.sync_api import expect, sync_playwright
        from app.library.routes import assign_object_to_location
        from app.library.scan_sessions import ScanSessionStore
        from app.library.store import LibraryStore

        root = app.config["DOCUMENT_ROOT"]
        lib, objects, sessions = LibraryStore(root), ObjectStore(root), ScanSessionStore(root)
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        with sync_playwright() as playwright:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            engine = {"executable_path": configured} if configured else {"channel": "chromium"}
            with playwright.chromium.launch(headless=True, **engine) as browser:
                for width, language, code in ((390, "de", "9780306406157"), (390, "en", "9780131103627"),
                                             (1280, "de", "9780140328726"), (1280, "en", "9780262033848")):
                    with self.subTest(width=width, language=language):
                        first = objects.create({"name": "First " + code, "type": "book", "identifier": code}, "owner")
                        second = objects.create({"name": "Second " + code, "type": "book", "identifier": code}, "owner")
                        shelf_a = lib.create_location("Regal A " + code, "owner")
                        shelf_b = lib.create_location("Regal B " + code, "owner")
                        target = lib.create_location("Target " + code, "owner")
                        with app.app_context():
                            for item, shelf in ((first, shelf_a), (second, shelf_b)):
                                assign_object_to_location(item["object_id"], shelf["location_id"], "owner", root=root)
                        before = {item["object_id"]: lib.assignment(item["object_id"]) for item in (first, second)}
                        fixture_session = sessions.start("owner", target["location_id"], target["name"])
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        cookie = self.client.get_cookie(name)
                        mobile = width == 390
                        with self._finish_owned_scan_fixture(sessions, fixture_session["session_id"]), \
                                browser.new_context(viewport={"width": width, "height": 850}, is_mobile=mobile,
                                                 has_touch=mobile, service_workers="block") as context:
                            context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
                            page = context.new_page()
                            page.route("**/*", lambda route: route.continue_()
                                       if route.request.url.startswith(origin + "/") else route.abort())
                            posts = []
                            page.on("request", lambda req: posts.append(req) if req.method == "POST"
                                    and req.url == origin + "/library/assign" else None)
                            page.bring_to_front()
                            page.goto(origin + "/library?location=" + target["location_id"] + "#bulk-scan")
                            expect(page.locator("html")).to_have_attribute("lang", language)
                            entry = page.locator("#bulk-book-code")
                            expect(page.locator("#bulk-session-status")).to_contain_text(
                                "Sitzung läuft:" if language == "de" else "Session running:"
                            )
                            expect(entry).to_be_enabled()
                            expect(page.locator("#bulk-scan-book")).to_be_enabled()
                            expect(page.locator("#bulk-location")).to_have_value(target["location_id"])
                            group = page.get_by_role("group", name="Offene Exemplarwahl" if language == "de" else "Pending copy choice")
                            entry.fill(code)
                            expect(entry).to_have_value(code)
                            expect(entry).to_be_focused()
                            try:
                                with page.expect_response(lambda r: r.url.endswith("/library/assign")) as denied:
                                    page.keyboard.press("Enter")
                            except Exception:
                                diagnostic = page.evaluate("""() => ({
                                  focus: document.activeElement?.id,
                                  hasFocus: document.hasFocus(),
                                  inputDisabled: document.getElementById('bulk-book-code')?.disabled,
                                  scanDisabled: document.getElementById('bulk-scan-book')?.disabled,
                                  status: document.getElementById('bulk-session-status')?.textContent,
                                  result: document.getElementById('bulk-status')?.textContent?.slice(0, 200)
                                })""")
                                self.fail(f"Initial keyboard assignment did not receive a response: {diagnostic!r}; requests={len(posts)}")
                            self.assertEqual(409, denied.value.status)
                            expect(group).to_be_visible()
                            expect(group.locator("strong")).to_contain_text(code)
                            expect(group.locator("strong")).to_be_focused()
                            self.assertEqual(before, {key: lib.assignment(key) for key in before})
                            self.assertEqual(0, sessions.get("owner")["total"])
                            group.get_by_role("button", name="Auswahl abbrechen" if language == "de" else "Cancel choice").press("Enter")
                            expect(entry).to_be_focused()
                            expect(group).to_have_count(0)
                            self.assertEqual(1, len(posts))
                            with page.expect_response(lambda r: r.url.endswith("/library/assign")) as again:
                                entry.press("Enter")
                            self.assertEqual(409, again.value.status)
                            expect(group).to_be_visible()
                            entry.fill("NEXT-SYNTHETIC-CODE")
                            group.locator("strong").focus()
                            page.keyboard.press("Tab")
                            expect(group.get_by_role("button", name=first["name"], exact=False)).to_be_focused()
                            page.keyboard.press("Tab")
                            chosen = group.get_by_role("button", name=second["name"], exact=False)
                            expect(chosen).to_be_focused()
                            with page.expect_response(lambda r: r.url.endswith("/library/assign")) as accepted:
                                page.keyboard.press("Enter")
                            self.assertEqual(200, accepted.value.status)
                            self.assertEqual(second["object_id"], accepted.value.json()["object_id"])
                            expect(entry).to_have_value("NEXT-SYNTHETIC-CODE")
                            expect(group).to_have_count(0)
                            self.assertEqual(3, len(posts))
                            self.assertEqual(before[first["object_id"]], lib.assignment(first["object_id"]))
                            self.assertEqual(target["location_id"], lib.assignment(second["object_id"])["location_id"])
                            self.assertEqual(1, sessions.get("owner")["assigned"])

    def test_bulk_scan_entry_keyboard_uses_selected_language_and_keeps_shelf(self):
        from playwright.sync_api import sync_playwright
        from app.library.store import LibraryStore

        root = app.config["DOCUMENT_ROOT"]
        shelf = LibraryStore(root).create_location("Fixture shelf", "owner")
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        location_url = f'{origin}/library?location={shelf["location_id"]}'
        with sync_playwright() as playwright:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            engine = {"executable_path": configured} if configured else {"channel": "chromium"}
            browser = playwright.chromium.launch(headless=True, **engine)
            try:
                for width, height, mobile in ((390, 650, True), (1280, 800, False)):
                    context = browser.new_context(viewport={"width": width, "height": height},
                                                  is_mobile=mobile, has_touch=mobile, service_workers="block")
                    try:
                        self._check_bulk_scan_language_context(context, origin, location_url, shelf,
                                                               root, width, mobile)
                    finally:
                        context.close()
            finally:
                browser.close()

    def _check_bulk_scan_language_context(self, context, origin, location_url, shelf, root, width, mobile):
        from playwright.sync_api import expect
        from app.library.scan_sessions import ScanSessionStore

        page = context.new_page()
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                   else route.abort())
        mutations = []
        page.on("request", lambda request: mutations.append(request.url)
                if request.method == "POST" and request.url in {
                    origin + "/library/scan-session", origin + "/library/assign",
                } else None)
        page.goto(origin + "/auth/login")
        username = page.locator('input[name="username"]')
        username.fill("owner")
        page.locator('input[name="password"]').fill("test-only-api-password")
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.locator("form").filter(has=username).locator('button[type="submit"]').click()

        for language, entry, photo, title in (
            ("de", "Massen-Scan starten", "Fotoeingang", "3 · Ein Regal voller Bücher erfassen"),
            ("en", "Start bulk scan", "Photo inbox", "3 · Scan a shelf of books"),
        ):
            with self.subTest(language=language, width=width, mobile=mobile):
                # The login language selector also saves an authenticated account's
                # preference. Reload the library using that existing selection.
                page.goto(origin + "/auth/login")
                switch = page.locator(f'form[action="/auth/language"] button[value="{language}"]')
                if switch.is_enabled():
                    with page.expect_navigation(wait_until="domcontentloaded"):
                        switch.click()
                page.goto(location_url, wait_until="domcontentloaded")
                self.assertEqual(mobile, page.evaluate("navigator.maxTouchPoints > 0"))
                expect(page.locator("html")).to_have_attribute("lang", language)
                link = page.locator("main").get_by_role("link", name=entry, exact=True)
                expect(link).to_have_attribute("href", "#bulk-scan")
                link.locator("xpath=preceding-sibling::a[1]").focus()
                page.keyboard.press("Tab")
                expect(link).to_be_focused()
                page.keyboard.press("Enter")
                expect(page).to_have_url(location_url + "#bulk-scan")
                heading = page.locator("#bulk-scan .card-header")
                expect(heading).to_have_text(title)
                expect(heading).to_be_in_viewport()
                expect(page.locator("#bulk-location")).to_have_value(shelf["location_id"])
                expect(page.locator("#bulk-session-start")).to_be_visible()
                expect(page.locator("#bulk-book-code")).to_be_disabled()
                # Exercise the real read-only code resolver through the scanner input,
                # not just the translated entry labels or an intercepted response.
                code = page.locator("#location-scan-code")
                status = page.locator("#bulk-status")
                code.fill("FIXTURE-NOT-REGISTERED")
                expect(status).to_have_text(
                    "Regalcode eingeben oder scannen und mit Enter bestätigen."
                    if language == "de" else "Enter or scan a shelf code and confirm with Enter."
                )
                with page.expect_response(lambda response: "/library/locations/resolve?" in response.url) as missing:
                    code.press("Enter")
                self.assertEqual("GET", missing.value.request.method)
                self.assertEqual(404, missing.value.status)
                expect(status).to_have_text("Regalcode nicht gefunden." if language == "de" else "Shelf code not found.")
                expect(page.locator("#bulk-location")).to_have_value("")
                code.fill(shelf["code"])
                with page.expect_response(lambda response: "/library/locations/resolve?" in response.url) as resolved:
                    code.press("Enter")
                self.assertEqual("GET", resolved.value.request.method)
                self.assertEqual(200, resolved.value.status)
                expect(status).to_have_text(
                    ("Aktiver Lagerort: " if language == "de" else "Active location: ") + shelf["name"]
                )
                expect(page.locator("#bulk-location")).to_have_value(shelf["location_id"])
                expect(page.locator("#bulk-book-code")).to_be_disabled()
                photo_link = page.locator("main").get_by_role("link", name=photo, exact=True)
                with page.expect_navigation(wait_until="domcontentloaded"):
                    if mobile:
                        photo_link.tap()
                    else:
                        photo_link.click()
                page.go_back(wait_until="domcontentloaded")
                expect(page.locator("html")).to_have_attribute("lang", language)
                expect(page.locator("#bulk-location")).to_have_value(shelf["location_id"])
                self.assertIsNone(ScanSessionStore(root).get("owner"))
        self.assertEqual([], mutations)

    def test_capture_success_return_focus_and_active_shelf(self):
        from playwright.sync_api import expect, sync_playwright
        from app.library.store import LibraryStore
        from app.library.scan_sessions import ScanSessionStore

        root = app.config["DOCUMENT_ROOT"]
        shelf = LibraryStore(root).create_location("Fixture capture shelf", "owner")
        sessions = ScanSessionStore(root)
        initial = sessions.start("owner", shelf["location_id"], shelf["name"])
        capture = self.client.post("/inventory/items", headers=self._csrf_headers(self.client, "/inventory"), data={
            "library_return": "1", "capture_request_id": "a" * 32,
            "library_location_id": shelf["location_id"], "item_type": "book",
            "title": "Synthetic capture title", "barcode": "9780131103627", "isbn": "9780131103627",
        })
        self.assertEqual(302, capture.status_code)
        self.assertTrue(capture.location.endswith("#books"))
        server = make_server("127.0.0.1", 0, app, threaded=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as pw:
            configured = os.getenv("SIMPLEOFFICE_INTAKE_CHROMIUM")
            engine = {"executable_path": configured} if configured else {"channel": "chromium"}
            browser = pw.chromium.launch(headless=True, **engine)
            try:
                for width, language, label in ((390, "de", "Zum Massen-Scan zurück"),
                                              (1280, "en", "Return to bulk scan")):
                    with self.subTest(width=width, language=language):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        cookie = self.client.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
                        context = browser.new_context(viewport={"width": width, "height": 700},
                                                      is_mobile=width == 390, has_touch=width == 390,
                                                      service_workers="block")
                        try:
                            context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": origin}])
                            page = context.new_page()
                            mutations = []
                            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                            page.on("request", lambda request: mutations.append(request.url) if request.method == "POST" else None)
                            page.goto(origin + capture.location, wait_until="load")
                            back = page.get_by_role("link", name=label, exact=True)
                            expect(back).to_be_in_viewport()
                            back.focus()
                            page.keyboard.press("Enter")
                            expect(page.locator("#bulk-scan")).to_be_in_viewport()
                            expect(page.locator("#bulk-scan")).to_be_focused()
                            expect(page.locator("#bulk-location")).to_have_value(shelf["location_id"])
                            expect(page.locator("#bulk-book-code")).to_be_enabled()
                            self.assertEqual([], mutations)
                            self.assertEqual(initial, sessions.get("owner"))
                        finally:
                            context.close()
            finally:
                browser.close()

    def test_download_then_share_the_exact_pdf_without_reselecting_a_file(self):
        from playwright.sync_api import expect, sync_playwright

        root = app.config["DOCUMENT_ROOT"]
        federation = FederationStore(root)
        with app.app_context():
            for peer_id, permitted in (("scan-destination", True), ("scan-unselected", False)):
                federation.save_peer(peer_id, peer_id, f"https://{peer_id}.invalid", "synthetic-only",
                                     {"documents": {"send": permitted}})
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as playwright, browser_fixture.InventoryIntakeBrowserTests._mobile_context(playwright) as context:
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                       else route.abort())
            page.goto(origin + "/auth/login")
            username = page.locator('input[name="username"]')
            username.fill("owner")
            page.locator('input[name="password"]').fill("test-only-api-password")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.locator("form").filter(has=username).locator('button[type="submit"]').click()
            page.goto(origin + "/documents/images#capture-first", wait_until="domcontentloaded")
            capture_actions = page.locator("#capture-first")
            english = page.locator("html").get_attribute("lang") == "en"
            book_scan = capture_actions.get_by_role(
                "link", name="Scan book pages" if english else "Buchseiten scannen", exact=True,
            )
            expect(book_scan).to_be_visible()
            # Reach the new action by keyboard without taking or importing a photo.
            capture_actions.locator("#photo-snapshot-entry").focus()
            page.keyboard.press("Tab")
            expect(capture_actions.locator('a[href="#mobile-photo-import"]')).to_be_focused()
            page.keyboard.press("Tab")
            expect(book_scan).to_be_focused()
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.keyboard.press("Enter")
            expect(page).to_have_url(origin + "/library/book-scan")
            share = page.locator("form[data-scan-share]")
            expect(share).to_be_hidden()
            page.locator("#book-scan-files").set_input_files({
                "name": "fixture.png", "mimeType": "image/png", "buffer": image_file("Book scanner example"),
            })
            with page.expect_download() as exported:
                page.locator("[data-scan-download]").click()
            exact_pdf = exported.value.path().read_bytes()
            expect(share).to_be_visible()
            expect(share.locator('input[type="file"]')).to_have_count(0)
            expect(share.locator('option[value="scan-unselected"]')).to_have_count(0)
            self.assertFalse(Shares(root).path.exists(), "Creating a PDF must not publish it")
            share.locator('select[name="peer_id"]').select_option("scan-destination")
            share.locator('input[name="confirm"]').check()
            with page.expect_navigation(wait_until="domcontentloaded"):
                share.locator('button[type="submit"]').click()
            offer = page.locator("[data-book-offer]")
            expect(offer).to_be_visible()
            code = offer.get_attribute("data-book-offer")
            with app.app_context():
                self.assertEqual(exact_pdf, Shares(root).read("scan-destination", code)[0])


    def test_csv_mapping_preview_and_import_in_mobile_browser(self):
        self._check_csv_import_in_mobile_browser("de")

    def test_csv_mapping_preview_and_import_in_english_mobile_browser(self):
        self._check_csv_import_in_mobile_browser("en")

    def _check_csv_import_in_mobile_browser(self, language):
        from playwright.sync_api import expect, sync_playwright

        root = app.config["DOCUMENT_ROOT"]
        objects = ObjectStore(root)
        before = list(objects.iter_owned_inventory("owner"))
        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as playwright, browser_fixture.InventoryIntakeBrowserTests._mobile_context(playwright) as context:
            page = context.new_page()
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/")
                       else route.abort())
            page.goto(origin + "/auth/login")
            language_button = page.locator(f'form[action="/auth/language"] button[value="{language}"]')
            if language_button.is_enabled():
                with page.expect_navigation(wait_until="domcontentloaded"):
                    language_button.click()
            expect(page.locator("html")).to_have_attribute("lang", language)
            username = page.locator('input[name="username"]')
            username.fill("owner")
            page.locator('input[name="password"]').fill("test-only-api-password")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.locator("form").filter(has=username).locator('button[type="submit"]').click()
            page.goto(origin + "/library", wait_until="domcontentloaded")
            expect(page.locator("html")).to_have_attribute("lang", language)
            english = language == "en"
            page.get_by_role("link", name="Import CSV" if english else "CSV importieren", exact=True).click()
            expect(page.locator("[data-library-csv-import]")).to_have_attribute("data-language", language)
            page.locator('input[name="file"]').set_input_files({
                "name": "fixture.csv", "mimeType": "text/csv", "buffer": BOOKS,
            })
            page.get_by_role("button", name="Read columns" if english else "Spalten lesen").click()
            expect(page.locator("#library-csv-title")).to_have_value("printed_title")
            expect(page.locator("#library-csv-source-help")).to_contain_text(
                "A different name may add copies" if english else "Ein anderer Name kann weitere Exemplare anlegen"
            )
            page.get_by_role("button", name="Show preview" if english else "Vorschau anzeigen").click()
            expect(page.locator("[data-csv-rows] tr")).to_have_count(3)
            expect(page.locator("[data-csv-rows]")).to_contain_text("Unser Atlas")
            self.assertEqual(before, list(objects.iter_owned_inventory("owner")))

            page.get_by_role("button", name="Confirm import" if english else "Import bestätigen").click()
            expect(page.locator("[data-csv-status]")).to_have_text("3 created" if english else "3 angelegt")
            self.assertEqual(len(before) + 3, len(list(objects.iter_owned_inventory("owner"))))
            page.get_by_role("button", name="Show preview" if english else "Vorschau anzeigen").click()
            expect(page.locator("[data-csv-summary]")).to_have_text("3 already imported" if english else "3 bereits importiert")
            page.goto(origin + "/library?q=Unser+Atlas")
            expect(page.locator("main")).to_contain_text("Der Testatlas")

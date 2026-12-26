"""Real Chromium acceptance for both layouts of the Work stock entry."""

from contextlib import contextmanager
from io import BytesIO
import os
import threading
import unittest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None
from PIL import Image
from werkzeug.datastructures import FileStorage
from werkzeug.serving import make_server

from app import app
from app.inventory import InventoryEnrichmentStore
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase

HUB = "/inventory/manage"
CATALOG = "/documents/objects?asset=software"


@contextmanager
def app_origin(*, drain_requests=False):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    if drain_requests:
        # Joining serve_forever only joins the accept loop, not HTTP handlers.
        # Wait for accepted requests before the caller removes its fixture data.
        server.daemon_threads = False
        server.block_on_close = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_WORK_INVENTORY_BROWSER") == "1", "Chromium Work inventory gate")
class WorkInventoryBrowserTests(PublicHttpTestCase):
    def test_stock_is_reachable_and_software_can_be_created_from_work(self):
        if sync_playwright is None:
            self.fail("Work inventory gate requires Playwright")
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        store.create({"name": "Screw stock", "type": "consumable", "quantity": "2", "min_stock": "5"}, "owner")
        store.create({"name": "Editing licence", "type": "Lizenz", "description": "Local example", "location": "Box A",
                      "fields": {"Seats": "2,5"}}, "owner")
        for idx in range(1, 9):
            store.create({"name": f"Z Shortage {idx:02}", "type": "consumable", "quantity": "1",
                          "min_stock": "5"}, "owner")
        store.create({"name": "Healthy stock", "type": "consumable", "quantity": "10", "min_stock": "5"}, "owner")
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for width, name in ((1600, "Desktop Editor"), (390, "Mobile Editor")):
                    with self.subTest(width=width):
                        self._walk(browser, origin, width, name)
            finally:
                browser.close()
        for name in ("Desktop Editor", "Mobile Editor"):
            self.assertEqual(["Software"], [row["type"] for row in store.objects(name)])

    def test_mobile_library_keeps_original_title_on_inventory_card(self):
        if sync_playwright is None:
            self.fail("Work inventory gate requires Playwright")
        title = "Dokumente zur Zeit"
        entry = ObjectStore(app.config["DOCUMENT_ROOT"]).create(
            {"name": title, "type": "book", "location": "Shelf Alpha"}, "owner"
        )
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for language in ("de", "en"):
                    with self.subTest(language=language):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        cookie = self.client.get_cookie(cookie_name)
                        with browser.new_context(viewport={"width": 390, "height": 850}) as context:
                            context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                            page = context.new_page()
                            page.goto(origin + "/library#books", wait_until="load")
                            self.assertEqual(language, page.evaluate("window.SimpleOfficeI18n.language"))
                            if language == "en":
                                self.assertEqual("Documents", page.evaluate(
                                    "window.SimpleOfficeTranslations['Dokumente']"
                                ))
                            target = f"/inventory/{entry['object_id']}"
                            link = page.locator(f'a[href="{target}"]').filter(
                                has_text=f"#{entry['display_id']}"
                            )
                            row = link.locator("xpath=ancestor::tr[1]")
                            expect(row.locator("summary")).to_have_text(title)
                            action = "select for label or export" if language == "en" else "für Etikett oder Export auswählen"
                            choose = row.locator(f'input[type="checkbox"][name="object_id"][value="{entry["object_id"]}"]')
                            expect(choose).to_be_visible()
                            expect(choose).to_have_accessible_name(f"{title} {action}")
                            choose.press("Space")
                            expect(choose).to_be_checked()
                            choose.press("Space")
                            expect(choose).not_to_be_checked()
                            link.press("Enter")
                            expect(page).to_have_url(origin + target)
                            expect(page.locator("main h1")).to_have_text(title)
            finally:
                browser.close()

    def test_library_reveals_exact_copies_in_the_filtered_table(self):
        if sync_playwright is None:
            self.fail("Work inventory gate requires Playwright")
        store = ObjectStore(app.config["DOCUMENT_ROOT"])
        edition = "20baf022-163f-4787-a909-1758962a224f"
        source = store.create({"name": "Tent Book", "type": "book", "identifier": "9780000000021",
                               "location": "Shelf Alpha", "condition": "new",
                               "fields": {"library_edition_id": edition}}, "owner")
        second = store.create({"name": "Tent Book duplicate copy", "type": "book", "identifier": "9780000000021",
                               "location": "Shelf Beta", "condition": "used",
                               "fields": {"library_edition_id": edition}}, "owner")
        unrelated = store.create({"name": "Tent Book unrelated edition", "type": "book", "identifier": "9780000000021",
                                  "location": "Shelf Gamma"}, "owner")
        expected_url = f"/library/books/{source['object_id']}/copies"
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 800, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                username = page.locator('input[name="username"]')
                username.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=username).locator('button[type="submit"]').click()
                started = []
                page.on("request", lambda req: started.append(req.url) if req.url.endswith("/copies") else None)
                page.goto(origin + "/library?q=Tent+Book#books", wait_until="load")
                self.assertEqual([], started)
                panel = page.locator(f'[data-copies-url="{expected_url}"]')
                summary = panel.locator("xpath=ancestor::details[1]/summary")
                with page.expect_response(lambda res: res.url.endswith(expected_url)) as queried:
                    summary.press("Enter")
                self.assertEqual(200, queried.value.status)
                expect(panel.locator("[data-copy-status]")).to_have_text("2 Exemplare")
                copy = panel.locator("details").filter(has_text="Shelf Beta")
                copy.locator("summary").click()
                expect(copy.get_by_text("Zustand: Gebraucht", exact=True)).to_be_visible()
                expect(copy.locator("a")).to_have_attribute("href", origin + f"/inventory/{second['object_id']}")
                expect(panel.locator(f'a[href$="{unrelated["object_id"]}"]')).to_have_count(0)
                self.assertTrue(page.url.endswith("/library?q=Tent+Book#books"))
                summary.press("Enter")
                summary.press("Enter")
                expect(panel.locator("[data-copy-status]")).to_have_text("2 Exemplare")
                self.assertEqual([origin + expected_url], started)
                expect(page.locator("#books input[name='object_id']").first).to_be_visible()
            finally:
                browser.close()

    def test_object_table_fetches_only_selected_physical_copy_photo(self):
        if sync_playwright is None:
            self.fail("Work inventory gate requires Playwright")
        root = app.config["DOCUMENT_ROOT"]
        objects = ObjectStore(root)
        edition = "88c0f310-cce2-4893-82d0-26b26a321f64"
        data = {"type": "PC", "name": "Workshop fixture", "fields": {"library_edition_id": edition}}
        first = objects.create({**data, "location": "Cabinet Alpha", "condition": "new"}, "owner")
        second = objects.create({**data, "location": "Cabinet Beta", "condition": "used"}, "owner")
        bulk = objects.create({**data, "quantity": "9"}, "owner")
        unrelated = objects.create({**data, "fields": {}, "location": "Cabinet Gamma"}, "owner")
        content = BytesIO()
        Image.new("RGB", (8, 6), "blue").save(content, format="PNG")
        content.seek(0)
        photo = InventoryEnrichmentStore(root).save_photo(
            second["object_id"], FileStorage(stream=content, filename="blue.png"), "owner", "title")
        copies_url = f"/library/objects/{first['object_id']}/copies?view=inventory-table"
        media_url = f"/inventory/media/{second['object_id']}/{photo['filename']}"
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 390, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                user = page.locator('input[name="username"]')
                user.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                page.evaluate("""() => localStorage.setItem(
                    'simpleoffice.record-table.detail.v1.objects.owner', 'detail')""")
                requests = []
                page.on("request", lambda req: requests.append(req.url) if
                        "/copies?view=inventory-table" in req.url or "/inventory/media/" in req.url else None)
                page.goto(origin + "/documents/objects?view=table&q=Workshop")
                panel = page.locator(f'[data-copies-url="{copies_url}"]')
                expect(panel.locator("[data-record-load]")).to_be_visible()
                self.assertEqual([], requests)
                with page.expect_response(lambda res: res.url.endswith(copies_url)) as copies:
                    panel.locator("[data-record-load]").click()
                self.assertEqual(200, copies.value.status)
                expect(panel.locator("[data-copy-object]")).to_have_count(2)
                for excluded in (bulk, unrelated):
                    expect(panel.locator(f'[data-copy-object="{excluded["object_id"]}"]')).to_have_count(0)
                copy = panel.locator(f'[data-copy-object="{second["object_id"]}"]')
                expect(copy.locator("summary")).to_contain_text("Cabinet Beta")
                self.assertEqual([origin + copies_url], requests)
                with page.expect_response(lambda res: res.url.endswith(media_url)) as media:
                    copy.locator("summary").press("Enter")
                self.assertEqual(200, media.value.status)
                image = copy.locator("img")
                image.evaluate("(image) => image.decode()")
                expect(image).to_be_visible()
                expect(copy.locator("p")).to_have_text("Condition: Used" if
                                                      page.locator("html").get_attribute("lang") == "en"
                                                      else "Zustand: Gebraucht")
                expect(copy.locator("a")).to_have_attribute("href", origin + f"/inventory/{second['object_id']}")
                self.assertEqual([origin + copies_url, origin + media_url], requests)
            finally:
                browser.close()

    def test_stock_and_software_remember_independent_expanded_fields(self):
        if sync_playwright is None:
            self.fail("Work inventory gate requires Playwright")
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        objects.create({"type": "PC", "name": "Office fixture", "location": "Shelf P", "identifier": "PC-001",
                        "fields": {"Voltage": "12"}}, "owner")
        objects.create({"type": "Software", "name": "Editor fixture", "location": "Rack S", "identifier": "APP-01"}, "owner")
        stock = "/documents/objects?view=table&q=Office&property=Voltage"
        software = "/documents/objects?view=table&asset=software&q=Editor"
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 390, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                user = page.locator('input[name="username"]')
                user.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                for key in ("objects.owner", "software.owner"):
                    page.evaluate("(key) => localStorage.setItem('simpleoffice.record-table.detail.v1.' + key, 'detail')", key)
                copy_requests = []
                page.on("request", lambda req: copy_requests.append(req.url) if
                        "/copies?view=inventory-table" in req.url else None)
                for path, retained, hidden in ((stock, "location", "identifier"), (software, "identifier", "location")):
                    page.goto(origin + path)
                    panel = page.locator("[data-record-fields-panel]")
                    panel.locator("summary").click()
                    panel.locator(f'input[value="{hidden}"]').uncheck()
                    if path == stock:
                        for name in ("copies", "custom-property"):
                            panel.locator(f'input[value="{name}"]').uncheck()
                    else:
                        expect(panel.locator('input[value="copies"]')).to_have_count(0)
                    panel.locator('button[type="submit"]').click()
                    expect(page.locator(f'[data-record-field="{retained}"]')).to_be_visible()
                    expect(page.locator(f'[data-record-field="{hidden}"]')).to_be_hidden()
                    page.reload()
                    expect(page.locator(f'[data-record-field="{retained}"]')).to_be_visible()
                    expect(page.locator(f'[data-record-field="{hidden}"]')).to_be_hidden()
                page.goto(origin + stock)
                for name in ("copies", "custom-property"):
                    detail = page.locator(f'[data-record-field="{name}"]')
                    expect(detail).to_have_count(1)
                    expect(detail).to_be_hidden()
                expect(page.get_by_role("columnheader", name="Voltage")).to_be_visible()
                expect(page.locator('[data-record-field="identifier"]')).to_be_hidden()
                page.locator("[data-record-fields-panel] summary").click()
                page.locator("[data-record-fields-reset]").click()
                expect(page.locator('[data-record-field="identifier"]')).to_be_visible()
                for name in ("copies", "custom-property"):
                    expect(page.locator(f'[data-record-field="{name}"]')).to_be_visible()
                self.assertEqual([], copy_requests)
                page.goto(origin + software)
                expect(page.locator('[data-record-field="location"]')).to_be_hidden()
            finally:
                browser.close()

    def test_library_can_keep_publication_details_without_loading_hidden_copies(self):
        if sync_playwright is None:
            self.fail("Work inventory gate requires Playwright")
        source = ObjectStore(app.config["DOCUMENT_ROOT"]).create({
            "name": "Book Layout Fixture", "type": "book", "identifier": "9780000000021",
            "fields": {"publisher": "Fixture Press", "publication_year": "2021", "edition": "2"},
        }, "owner")
        copies_url = f"/library/books/{source['object_id']}/copies"
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 390, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                user = page.locator('input[name="username"]')
                user.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                requests = []
                page.on("request", lambda req: requests.append(req.url) if req.url.endswith(copies_url) else None)
                page.goto(origin + "/library?q=Book+Layout+Fixture#books")
                preferences = page.locator("[data-record-fields-panel]")
                preferences.locator("summary").click()
                preferences.locator('input[value="copies"]').uncheck()
                preferences.locator('input[value="edition"]').uncheck()
                preferences.locator('button[type="submit"]').click()
                page.reload()
                panel = page.locator(f'[data-copies-url="{copies_url}"]')
                row = panel.locator("xpath=ancestor::details[1]")
                row.locator("summary").press("Enter")
                expect(row.locator('[data-record-field="publisher"]')).to_contain_text("Fixture Press")
                expect(row.locator('[data-record-field="year"]')).to_contain_text("2021")
                expect(row.locator('[data-record-field="edition"]')).to_be_hidden()
                expect(panel).to_be_hidden()
                self.assertEqual([], requests)
                preferences.locator("summary").click()
                preferences.locator("[data-record-fields-reset]").click()
                expect(row.locator('[data-record-field="edition"]')).to_be_visible()
                expect(panel.locator("[data-record-load]")).to_be_visible()
                self.assertEqual([], requests)
                with page.expect_response(lambda res: res.url.endswith(copies_url)) as queried:
                    panel.locator("[data-record-load]").click()
                self.assertEqual(200, queried.value.status)
                self.assertEqual([origin + copies_url], requests)
            finally:
                browser.close()

    def test_scanning_shared_location_requires_explicit_choice_then_clears_old_selection(self):
        if sync_playwright is None:
            self.fail("Work inventory gate requires Playwright")
        store = LibraryStore(app.config["DOCUMENT_ROOT"])
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                for language, inactive in (
                    ("de", "Dieser Code ist inaktiv. Bitte einen aktiven Lagerort wählen."),
                    ("en", "This code is inactive. Please choose an active location."),
                ):
                    with self.subTest(language=language):
                        self._check_shared_location_choice(browser, origin, store, language, inactive)
            finally:
                browser.close()

    def _check_shared_location_choice(self, browser, origin, store, language, inactive):
        code = "SHARED-2026-" + language.upper()
        first = store.create_location("Regal Rot " + language, "owner", code=code)
        second = store.create_location("Regal Blau " + language, "owner")
        review = store.plan_location_code_change(code, "add", second["location_id"], "owner")
        store.apply_location_code_change(code, "add", second["location_id"], "owner", expected=review["revision"])
        page = browser.new_page(viewport={"width": 390, "height": 900}, service_workers="block")
        try:
            page.goto(origin + "/auth/login")
            username = page.locator('input[name="username"]')
            username.fill("owner")
            page.locator('input[name="password"]').fill("test-only-api-password")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.locator("form").filter(has=username).locator('button[type="submit"]').click()
            page.goto(origin + "/auth/login")
            switch = page.locator(f'form[action="/auth/language"] button[value="{language}"]')
            if switch.is_enabled():
                with page.expect_navigation(wait_until="domcontentloaded"):
                    switch.click()
            page.goto(origin + "/library?location=" + first["location_id"] + "#bulk-scan")
            expect(page.locator("html")).to_have_attribute("lang", language)
            writes = []
            page.on("request", lambda request: writes.append(request.url) if request.method == "POST" else None)
            selected = page.locator("#bulk-location")
            entry = page.locator("#location-scan-code")
            group = page.locator("#bulk-location-choices")
            expect(selected).to_have_value(first["location_id"])
            entry.fill(code)
            with page.expect_response(lambda response: "/library/locations/resolve?" in response.url) as shared:
                entry.press("Enter")
            self.assertEqual("GET", shared.value.request.method)
            self.assertEqual(409, shared.value.status)
            expect(group.get_by_role("button", name=first["name"], exact=True)).to_be_visible()
            expect(selected).to_have_value("")
            group.get_by_role("button", name=second["name"], exact=True).click()
            expect(selected).to_have_value(second["location_id"])
            expect(group).to_be_hidden()
            for target in (first, second):
                proposal = store.plan_location_code_change(code, "deactivate", target["location_id"], "owner")
                store.apply_location_code_change(code, "deactivate", target["location_id"], "owner", expected=proposal["revision"])
            entry.fill("")
            entry.fill(code)
            with page.expect_response(lambda response: "/library/locations/resolve?" in response.url) as disabled:
                entry.press("Enter")
            self.assertEqual("GET", disabled.value.request.method)
            self.assertEqual(409, disabled.value.status)
            expect(page.locator("#bulk-status")).to_have_text(inactive)
            expect(selected).to_have_value("")
            expect(group).to_be_hidden()
            self.assertEqual([], writes)
        finally:
            page.close()

    def _walk(self, browser, origin, width, name):
        page = browser.new_page(viewport={"width": width, "height": 900}, service_workers="block")
        try:
            page.goto(origin + "/auth/login")
            username = page.locator('input[name="username"]')
            username.fill("owner")
            page.locator('input[name="password"]').fill("test-only-api-password")
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.locator("form").filter(has=username).locator('button[type="submit"]').click()
            page.goto(origin + "/documents/dashboard")
            toggle = page.locator('button[aria-controls="main-navigation"]')
            if width < 800:
                expect(toggle).to_be_visible()
                toggle.click()
            page.locator("#nav-work").click()
            page.locator(f'ul[aria-labelledby="nav-work"] a[href="{HUB}"]').click()
            expect(page).to_have_url(origin + HUB)
            main = page.locator("main")
            expect(main.locator('a[href="/library#locations"]')).to_be_visible()
            expect(main.get_by_role("link", name="Screw stock")).to_be_visible()
            main.locator(f'a[href="{HUB}?stock=low"]').click()
            expect(page).to_have_url(origin + HUB + "?stock=low")
            expect(main.get_by_role("link", name="Z Shortage 08")).to_be_visible()
            expect(main.get_by_role("link", name="Healthy stock")).to_have_count(0)
            main.locator(f'a[href="{HUB}"]').click()
            main.locator(f'a[href="{CATALOG}"]').click()
            expect(page).to_have_url(origin + CATALOG)
            expect(page.get_by_role("heading", name="Editing licence")).to_be_visible()
            expect(page.get_by_role("heading", name="Screw stock")).to_have_count(0)
            if width == 1600:
                main.locator('a[href*="view=table"]').click()
                row = main.locator("details[data-record-level]").first
                expect(row.locator("summary").first).to_have_text("Editing licence")
                expect(row).not_to_have_attribute("open", "")
                row.locator("summary").first.press("Enter")
                expect(row).to_have_attribute("open", "")
                expect(row.get_by_text("Box A", exact=False).first).to_be_visible()
                page.reload()
                expect(row).not_to_have_attribute("open", "")
                prefs = main.locator("[data-record-default-form]")
                prefs.locator("select").select_option("detail")
                prefs.locator('button[type="submit"]').click()
                expect(row).to_have_attribute("open", "")
                page.reload()
                expect(row).to_have_attribute("open", "")
                prefs.locator("select").select_option("simple")
                prefs.locator('button[type="submit"]').click()
                expect(row).not_to_have_attribute("open", "")
                page.reload()
                expect(row).not_to_have_attribute("open", "")
                property_select = main.locator('select[name="property"]')
                property_select.locator("xpath=ancestor::details[1]").locator("summary").click()
                property_select.select_option("Seats")
                main.locator('select[name="property_kind"]').select_option("number")
                main.locator('select[name="sort"]').select_option("custom_property")
                main.locator('input[name="property_match"]').fill("2.50")
                filters = property_select.locator("xpath=ancestor::form")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    filters.locator('button[type="submit"]').click()
                expect(main.get_by_role("columnheader", name="Seats")).to_be_visible()
                expect(main.get_by_role("cell", name="2,5")).to_be_visible()
            form = page.locator("#new-object-form")
            expect(form.locator('[name="type"]')).to_have_value("Software")
            form.locator('[name="name"]').fill(name)
            with page.expect_navigation(wait_until="domcontentloaded"):
                form.locator('button[type="submit"]').click()
            expect(page.locator("main h1")).to_contain_text(name)
        finally:
            page.close()

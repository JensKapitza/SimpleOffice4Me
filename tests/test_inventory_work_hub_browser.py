"""Real Chromium acceptance for both layouts of the Work stock entry."""

from contextlib import contextmanager
import os
import threading
import unittest

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None
from werkzeug.serving import make_server

from app import app
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase

HUB = "/inventory/manage"
CATALOG = "/documents/objects?asset=software"


@contextmanager
def app_origin():
    server = make_server("127.0.0.1", 0, app, threaded=True)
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
                prefs.locator("button").click()
                expect(row).to_have_attribute("open", "")
                page.reload()
                expect(row).to_have_attribute("open", "")
                prefs.locator("select").select_option("simple")
                prefs.locator("button").click()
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

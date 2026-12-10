"""Browser acceptance for export followed by a read-only JSON preview."""
import os
import re
import unittest

from app import app
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_inventory_work_hub_browser import app_origin


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_LIBRARY_CATALOG_BROWSER") == "1", "Catalog browser gate")
class CatalogJsonPreviewBrowserTests(PublicHttpTestCase):
    def test_mobile_export_download_and_preview_without_commit(self):
        from playwright.sync_api import expect, sync_playwright

        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        book = {"type": "book", "name": "Atlas example", "identifier": "9783161484100", "tags": ["isbn"]}
        for location in ("Regal A", "Regal B"):
            objects.create({**book, "location": location}, "owner")
        before = list(objects.iter_owned_inventory("owner"))
        with app_origin() as origin, sync_playwright() as playwright:
            executable = os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH")
            browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
            try:
                page = browser.new_page(viewport={"width": 320, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                user = page.locator('input[name="username"]')
                user.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                for width in (320, 390):
                    with self.subTest(width=width):
                        page.set_viewport_size({"width": width, "height": 900})
                        page.goto(origin + "/library")
                        with page.expect_download() as downloaded:
                            page.locator('a[href="/library/export/own-books.json"]').click()
                        page.locator('a[href="/library/import/own-books.json"]').click()
                        form = page.locator("main form")
                        form.locator('input[type="file"]').set_input_files(downloaded.value.path())
                        submit = form.get_by_role("button", name=re.compile(r"^(Datei prüfen|Check file)$"))
                        submit.scroll_into_view_if_needed()
                        box = submit.bounding_box()
                        self.assertIsNotNone(box)
                        self.assertGreaterEqual(box["x"], 0)
                        self.assertLessEqual(box["x"] + box["width"], width + 1)
                        with page.expect_navigation(wait_until="domcontentloaded"):
                            submit.click()
                        result = page.locator('section[aria-labelledby="book-json-results"]')
                        expect(result).to_contain_text(re.compile(r"(Bereits im eigenen Bestand|Already in your catalog): 2"))
                        for shelf in ("Regal A", "Regal B"):
                            expect(result).to_contain_text(shelf)
                        expect(result.get_by_role("button")).to_have_count(0)
            finally:
                browser.close()
        self.assertEqual(list(objects.iter_owned_inventory("owner")), before)

    def test_mobile_adds_new_copies_only_after_review(self):
        import json
        from playwright.sync_api import expect, sync_playwright

        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        fixture = {"format": "simpleoffice.library.owned-catalog", "version": 1, "books": [
            {"source_id": key, "title": "Atlas example", "location": key, "identities": {},
             "metadata": {"isbn": "9783161484100"}} for key in ("Regal A", "Regal B")
        ]}
        payload = {"name": "books.json", "mimeType": "application/json", "buffer": json.dumps(fixture).encode()}
        with app_origin() as origin, sync_playwright() as playwright:
            executable = os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH")
            browser = playwright.chromium.launch(**({"executable_path": executable} if executable else {}))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 900}, service_workers="block")
                page.goto(origin + "/auth/login")
                user = page.locator('input[name="username"]')
                user.fill("owner")
                page.locator('input[name="password"]').fill("test-only-api-password")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.locator("form").filter(has=user).locator('button[type="submit"]').click()
                page.goto(origin + "/library/import/own-books.json")
                page.locator("#book-json-upload").set_input_files(payload)
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.get_by_role("button", name=re.compile(r"^(Datei prüfen|Check file)$")).click()
                result = page.locator('section[aria-labelledby="book-json-results"]')
                expect(result).to_contain_text(re.compile(r"(Neue Exemplare|New copies): 2"))
                self.assertEqual(list(objects.iter_owned_inventory("owner")), [])
                confirm = page.locator("#book-json-confirm-form")
                confirm.locator('input[type="file"]').set_input_files(payload)
                with page.expect_navigation(wait_until="domcontentloaded"):
                    confirm.get_by_role("button", name=re.compile(r"^(Neue Exemplare übernehmen|Add new copies) \(2\)$")).click()
                expect(page.locator('section[aria-labelledby="book-json-imported"]')).to_contain_text(
                    re.compile(r"(Exemplare übernommen|Copies added): 2"))
            finally:
                browser.close()
        self.assertEqual({row["location"] for row in objects.iter_owned_inventory("owner")}, {"Regal A", "Regal B"})

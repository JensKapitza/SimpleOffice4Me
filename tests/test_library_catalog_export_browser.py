"""Mobile browser acceptance for the owned catalog download."""
import json
import os
import re
import unittest
from pathlib import Path

from app import app
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_inventory_work_hub_browser import app_origin


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_LIBRARY_CATALOG_BROWSER") == "1", "Catalog browser gate")
class CatalogExportBrowserTests(PublicHttpTestCase):
    def test_mobile_download_preserves_two_isbn_equal_copies(self):
        from playwright.sync_api import expect, sync_playwright

        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        fixture = {"type": "book", "name": "Atlas example", "identifier": "9783161484100", "tags": ["isbn"]}
        first = objects.create({**fixture, "location": "Regal A"}, "owner")["object_id"]
        second = objects.create({**fixture, "location": "Regal B"}, "owner")["object_id"]
        forbidden = objects.create({**fixture, "name": "Private test title"}, "other")["object_id"]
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
                page.goto(origin + "/library")
                link = page.get_by_role("link", name=re.compile(r"^(Eigene Bücher|Own books) \(JSON\)$"))
                expect(link).to_have_attribute("href", "/library/export/own-books.json")
                for width in (320, 390):
                    with self.subTest(width=width):
                        page.set_viewport_size({"width": width, "height": 900})
                        link.scroll_into_view_if_needed()
                        box = link.bounding_box()
                        self.assertIsNotNone(box)
                        self.assertGreaterEqual(box["x"], 0)
                        self.assertLessEqual(box["x"] + box["width"], width + 1)
                        with page.expect_download() as downloading:
                            link.click()
                        download = downloading.value
                        self.assertEqual(download.suggested_filename, "simpleoffice-own-books.json")
                        payload = json.loads(Path(download.path()).read_bytes())
                        entries = {entry["source_id"]: entry for entry in payload["books"]}
                        self.assertEqual(set(entries), {first, second})
                        self.assertNotIn(forbidden, entries)
                        self.assertEqual({row["metadata"]["isbn"] for row in entries.values()}, {"9783161484100"})
                        self.assertEqual({row["location"] for row in entries.values()}, {"Regal A", "Regal B"})
            finally:
                browser.close()

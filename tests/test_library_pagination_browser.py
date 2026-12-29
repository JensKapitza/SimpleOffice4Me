"""Chromium acceptance of ordinary filtered physical-book list pagination."""

import hashlib
import os
import unittest
import uuid
from urllib.parse import parse_qs, urljoin, urlsplit

from app import app
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_library_presence_browser import app_origin

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_LIBRARY_PAGINATION_BROWSER") == "1", "Chromium library pagination gate")
class LibraryPaginationBrowserTests(PublicHttpTestCase):
    def test_filtered_page_keyboard_navigation_does_not_carry_hidden_selection(self):
        if sync_playwright is None:
            self.fail("Chromium library pagination gate requires Playwright")
        entries = [
            (str(uuid.uuid5(uuid.NAMESPACE_URL, f"fixture:library-page-browser-{number}")),
             hashlib.sha256(f"book-{number}".encode()).hexdigest(),
             {"name": f"Browser page book {number:03d}",
              "fields": {"authors": "Fixture author", "genre": "History"}})
            for number in range(83)
        ]
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        self.assertEqual(83, objects.create_library_imports(entries, "owner", count=len(entries))["created"])
        excluded = objects.create({"name": "Browser page book other",
                                   "type": "book", "fields": {"authors": "Other author", "genre": "History"}}, "owner")
        expected = [entry[0] for entry in reversed(entries)]
        filters = {"q": "Browser page book", "author": "Fixture author", "genre": "History"}

        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None,
                headless=True, args=["--no-sandbox"],
            )
            try:
                for width, language, labels in (
                    (390, "de", ("Seite", "Nächste Seite", "Vorherige Seite")),
                    (1280, "en", ("Page", "Next page", "Previous page")),
                ):
                    with self.subTest(width=width, language=language):
                        self._check_pages(browser, origin, width, language, labels, filters, expected, excluded)
            finally:
                browser.close()

    def _check_pages(self, browser, origin, width, language, labels, filters, expected, excluded):
        response = self.client.post("/auth/language", data={"language": language},
                                    headers=self._csrf_headers(self.client, "/library"))
        self.assertEqual(302, response.status_code)
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        cookie = self.client.get_cookie(name)
        self.assertIsNotNone(cookie)
        with browser.new_context(viewport={"width": width, "height": 900}, service_workers="block") as context:
            context.route("**/*", lambda route: route.continue_()
                          if route.request.url.startswith(origin + "/") else route.abort())
            context.add_cookies([{"name": name, "value": cookie.value, "url": origin}])
            page = context.new_page()
            page.bring_to_front()
            self.assertEqual(200, page.goto(origin + "/library#books", wait_until="load").status)
            expect(page.locator("html")).to_have_attribute("lang", language)
            query = page.locator("#library-filter-query")
            query.fill(filters["q"])
            page.locator("#library-filter-author").fill(filters["author"])
            page.locator("#library-filter-genre").fill(filters["genre"])
            apply = page.locator("#apply-library-filters")
            apply.focus()
            expect(apply).to_be_focused()
            page.keyboard.press("Enter")
            page.wait_for_url(lambda url: all(parse_qs(urlsplit(url).query).get(key) == [value]
                                              for key, value in filters.items()), wait_until="domcontentloaded")
            self._assert_page(page, expected[:80], 1, labels, filters, excluded)
            next_link = page.locator("[data-library-books-next]")
            expect(next_link).to_have_text(labels[1])
            expect(next_link).to_be_visible()

            first = page.locator("#books input[name=object_id]").first
            first.focus()
            expect(first).to_be_focused()
            page.keyboard.press("Space")
            expect(first).to_be_checked()
            expect(page.locator("#books input[name=object_id]:checked")).to_have_count(1)
            next_link.focus()
            expect(next_link).to_be_focused()
            self._activate_link(page, origin, next_link)
            self._assert_page(page, expected[80:], 2, labels, filters, excluded)
            self.assertEqual("books", urlsplit(page.url).fragment)
            expect(page.locator("[data-library-books-next]")).to_have_count(0)
            expect(page.locator("#books input[name=object_id]:checked")).to_have_count(0)

            last = page.locator("#books input[name=object_id]").last
            last.focus()
            expect(last).to_be_focused()
            page.keyboard.press("Space")
            expect(last).to_be_checked()
            first_page = page.locator("[data-library-books-first]")
            first_page.focus()
            expect(first_page).to_be_focused()
            page.keyboard.press("Tab")
            previous = page.locator("[data-library-books-previous]")
            expect(previous).to_be_focused()
            expect(previous).to_have_text(labels[2])
            self._activate_link(page, origin, previous)
            self._assert_page(page, expected[:80], 1, labels, filters, excluded)
            expect(page.locator("#books input[name=object_id]:checked")).to_have_count(0)
            expect(page.locator("[data-library-books-previous]")).to_have_count(0)

    @staticmethod
    def _activate_link(page, origin, link):
        target = urljoin(origin, link.get_attribute("href"))
        expect(link).to_be_focused()
        page.keyboard.press("Enter")
        page.wait_for_url(lambda url: url == target, wait_until="domcontentloaded")

    def _assert_page(self, page, ids, page_number, labels, filters, excluded):
        rows = page.locator("#books input[name=object_id]")
        expect(rows).to_have_count(len(ids))
        self.assertEqual(ids, rows.evaluate_all("inputs => inputs.map(input => input.value)"))
        self.assertNotIn(excluded["object_id"], ids)
        expect(page.locator("[data-library-book-pages] > span")).to_have_text(f"{labels[0]} {page_number}")
        for key, value in filters.items():
            field = "query" if key == "q" else key
            expect(page.locator(f"#library-filter-{field}")).to_have_value(value)

"""Original document labels stay distinct from translated Reader controls."""
import os
import threading
import unittest
from io import BytesIO

from bs4 import BeautifulSoup

from app import app
from app.document_store import DocumentStore
from app.reading_store import reader_version
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_document_reader import epub_bytes


class ReaderOriginalLabelsTests(PublicHttpTestCase):
    def _render(self, url, language):
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = language
        response = self.client.get(url)
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        self.assertEqual(language, page.html["lang"])
        return page.select_one("#main-content")

    def test_book_name_and_author_are_original_but_shelf_link_is_localized(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        book = store.import_upload(BytesIO(epub_bytes()), "Dokumente zur Zeit.epub", "owner")
        doc_id = book["document_id"]
        store.update_metadata(doc_id, author="owner", attributes={
            "reader_title": "Dokumente zur Zeit", "reader_author": "Notizen und Zeit",
        })
        before = store.get_document(doc_id)
        for language, label in (("de", "Bücherregal"), ("en", "Bookshelf")):
            with self.subTest(language=language):
                main = self._render(f"/documents/reader/{doc_id}", language)
                title = main.select_one("h1")
                self.assertEqual("Dokumente zur Zeit", title.get_text(strip=True))
                self.assertEqual("no", title.get("translate"))
                author = title.find_next_sibling("div")
                self.assertEqual("Notizen und Zeit", author.get_text(strip=True))
                self.assertEqual("no", author.get("translate"))
                shelf = main.select_one('a[href="/documents/reader"]')
                self.assertIn(label, shelf.get_text(strip=True))
                self.assertIsNone(shelf.find_parent(attrs={"translate": "no"}))
        after = store.get_document(doc_id)
        self.assertEqual(reader_version(before), reader_version(after))
        for key in ("reader_title", "reader_author"):
            self.assertEqual(before["attributes"][key], after["attributes"][key])

    def test_text_filename_is_original_in_each_language(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        doc = store.import_upload(BytesIO(b"Local text fixture"), "Dokumente zur Zeit.txt", "owner")
        for language, label in (("de", "Dokument"), ("en", "Document")):
            with self.subTest(language=language):
                main = self._render(f"/documents/reader/{doc['document_id']}/text", language)
                title = main.select_one("h1")
                self.assertEqual("Dokumente zur Zeit.txt", title.get_text(strip=True))
                self.assertEqual("no", title.get("translate"))
                self.assertIn(label, main.select_one("a").get_text(strip=True))

    @unittest.skipUnless(
        os.environ.get("SIMPLEOFFICE_READER_OPEN_LABELS_BROWSER") == "1",
        "Run the named opened-Reader Chromium acceptance in CI",
    )
    def test_opened_reader_original_labels_and_keyboard_back_links(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        book_id = store.import_upload(BytesIO(epub_bytes()), "Dokumente zur Zeit.epub", "owner")["document_id"]
        store.update_metadata(book_id, author="owner", attributes={
            "reader_title": "Dokumente zur Zeit", "reader_author": "Notizen und Zeit",
        })
        text_id = store.import_upload(BytesIO(b"Local text fixture"), "Dokumente zur Zeit.txt", "owner")["document_id"]
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    chromium = pw.chromium.launch()
                    try:
                        for language, bookshelf, document in (
                            ("de", "Bücherregal", "Dokument"),
                            ("en", "Bookshelf", "Document"),
                        ):
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = language
                            cookie = self.client.get_cookie(cookie_name)
                            for width in (390, 1280):
                                with self.subTest(language=language, width=width), chromium.new_context(
                                    viewport={"width": width, "height": 850},
                                ) as context:
                                    context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    for path, name, author, label, destination in (
                                        (f"/documents/reader/{book_id}", "Dokumente zur Zeit",
                                         "Notizen und Zeit", bookshelf, "/documents/reader"),
                                        (f"/documents/reader/{text_id}/text", "Dokumente zur Zeit.txt",
                                         None, document, f"/documents/{text_id}"),
                                    ):
                                        with self.subTest(path=path):
                                            response = page.goto(origin + path)
                                            self.assertEqual(200, response.status)
                                            main = page.locator("#main-content")
                                            expect(page.locator("html")).to_have_attribute("lang", language)
                                            heading = main.get_by_role("heading", level=1, name=name, exact=True)
                                            expect(heading).to_be_visible()
                                            expect(heading).to_have_attribute("translate", "no")
                                            if author is not None:
                                                credit = main.get_by_text(author, exact=True)
                                                expect(credit).to_be_visible()
                                                expect(credit).to_have_attribute("translate", "no")
                                            back = main.get_by_role("link", name=f"← {label}", exact=True)
                                            expect(back).to_be_visible()
                                            expect(back).to_have_attribute("href", destination)
                                            back.focus()
                                            expect(back).to_be_focused()
                                            back.press("Enter")
                                            expect(page).to_have_url(origin + destination)
                    finally:
                        chromium.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)

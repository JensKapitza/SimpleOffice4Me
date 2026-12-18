"""Original document labels stay distinct from translated Reader controls."""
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

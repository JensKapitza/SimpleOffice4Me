from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import app
from app import db as database
from app.document_store import DocumentStore
from app.epub_reader import EpubBook
from app.reading_store import ReaderVersionChanged, ReadingStateStore, reader_version
from app.pdf_limits import MAX_PDF_BYTES


def epub_bytes(
    *, unsafe: bool = False, encrypted: bool = False, cover: bool = False,
    toc_format: str = "", chapter_xml: str | None = None, sparse_toc: bool = False,
) -> bytes:
    output = io.BytesIO()
    chapter_count = 2 if toc_format else 1
    manifest = ['<item id="c1" href="chapter.xhtml" media-type="application/xhtml+xml"/>']
    if chapter_count == 2:
        manifest.append('<item id="c2" href="chapter2.xhtml" media-type="application/xhtml+xml"/>')
    spine = '<itemref idref="c1"/>'
    if chapter_count == 2:
        spine += '<itemref idref="c2"/>'
    if toc_format == "epub3":
        manifest.append('<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>')
    elif toc_format in {"ncx", "broken-ncx"}:
        manifest.append('<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>')
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
        )
        archive.writestr(
            "OEBPS/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            "<metadata><title>Testbuch</title><creator>Autor</creator></metadata>"
            '<manifest>' + "".join(manifest)
            + ('<item id="cover" href="cover.png" media-type="image/png" properties="cover-image"/>' if cover else '')
            + '</manifest><spine' + (' toc="ncx"' if toc_format in {"ncx", "broken-ncx"} else '') + '>'
            + spine + '</spine></package>',
        )
        archive.writestr(
            "OEBPS/chapter.xhtml",
            chapter_xml or (
                '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Kapitel Eins</title></head>'
                "<body><h1>Kapitel Eins</h1><p>Hallo &amp; sicher.</p><script>alert(1)</script></body></html>"
            ),
        )
        if chapter_count == 2:
            archive.writestr(
                "OEBPS/chapter2.xhtml",
                '<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Zweites Kapitel</h1>'
                '<p>Weiterlesen.</p></body></html>',
            )
        if toc_format == "epub3":
            archive.writestr(
                "OEBPS/nav.xhtml",
                '<html xmlns="http://www.w3.org/1999/xhtml" '
                'xmlns:epub="http://www.idpf.org/2007/ops"><body><nav epub:type="toc">'
                '<ol>' + ('' if sparse_toc else '<li><a href="chapter.xhtml">Vorspann</a></li>') +
                '<li><a href="chapter2.xhtml#section">Hauptteil</a></li></ol>'
                '</nav><a href="https://example.invalid/tracker">Extern</a></body></html>',
            )
        elif toc_format == "ncx":
            archive.writestr(
                "OEBPS/toc.ncx",
                '<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>'
                + ('' if sparse_toc else '<navPoint id="one"><navLabel><text>Vorspann NCX</text></navLabel>'
                   '<content src="chapter.xhtml"/></navPoint>')
                +
                '<navPoint id="two"><navLabel><text>Hauptteil NCX</text></navLabel>'
                '<content src="chapter2.xhtml#section"/></navPoint>'
                '</navMap></ncx>',
            )
        elif toc_format == "broken-ncx":
            archive.writestr("OEBPS/toc.ncx", "<not-valid-xml")
        if cover:
            archive.writestr("OEBPS/cover.png", b"\x89PNG\r\n\x1a\nreader-cover")
        if encrypted:
            archive.writestr("META-INF/encryption.xml", "<encryption/>")
        if unsafe:
            archive.writestr("../escape.txt", "no")
    return output.getvalue()


def font_marker(uri="OEBPS/fonts/example.ttf", algorithm="http://www.idpf.org/2008/embedding"):
    return (
        f'<enc:EncryptedData><enc:EncryptionMethod Algorithm="{algorithm}"/>'
        f'<enc:CipherData><enc:CipherReference URI="{uri}"/></enc:CipherData></enc:EncryptedData>'
    )


def epub_with_font_metadata(*, marker=None, extra_items="", extra_spine="", extra_members=None):
    font = "fonts/example.ttf"
    amendments = extra_members or {}
    if marker is None:
        marker = font_marker()
    encrypted = (
        '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
        'xmlns:enc="http://www.w3.org/2001/04/xmlenc#">' + marker + '</encryption>'
    )
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(epub_bytes(cover=True))) as source, zipfile.ZipFile(output, "w") as target:
        for name in source.namelist():
            content = source.read(name)
            if name == "OEBPS/content.opf":
                item = f'<item id="embedded" href="{font}" media-type="font/ttf"/>'
                content = content.replace(b"</manifest>", (item + extra_items + "</manifest>").encode())
                content = content.replace(b"</spine>", (extra_spine + "</spine>").encode())
            target.writestr(name, amendments.get(name, content))
        target.writestr("OEBPS/" + font, b"opaque placeholder, never decoded")
        target.writestr("META-INF/encryption.xml", encrypted)
        for name, data in amendments.items():
            if name not in source.namelist():
                target.writestr(name, data)
    return output.getvalue()


class ReaderStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = DocumentStore(self.root)
        self.document = self.store.import_upload(io.BytesIO(b"%PDF-1.4\nreader"), "book.pdf", "alice")
        self.reading = ReadingStateStore(self.root)
        self.version = reader_version(self.document)

    def test_progress_and_annotations_are_user_scoped_and_version_bound(self):
        alice = self.reading.save_progress(
            self.document["document_id"], "alice", {"page": 3}, 25, self.version
        )
        self.assertEqual(3, alice["locator"]["page"])
        self.assertEqual(25, alice["percent"])
        self.assertEqual(0, self.reading.state(self.document["document_id"], "bob")["percent"])

        note = self.reading.add_annotation(
            self.document["document_id"], "alice", {"page": 3}, "Prüfen", self.version
        )
        self.assertFalse(note["stale"])
        self.assertEqual(1, len(self.reading.annotations(self.document["document_id"], "alice")))
        self.assertEqual([], self.reading.annotations(self.document["document_id"], "bob"))

        with self.assertRaisesRegex(ValueError, "version changed"):
            self.reading.save_progress(
                self.document["document_id"], "alice", {"page": 4}, 30, "sha256:old:v1"
            )
        self.reading.delete_annotation(self.document["document_id"], "alice", note["annotation_id"])
        self.assertEqual([], self.reading.annotations(self.document["document_id"], "alice"))

    def test_stale_progress_is_never_restored_against_new_content_version(self):
        self.reading.save_progress(
            self.document["document_id"], "alice", {"page": 2}, 40, self.version
        )
        current = self.store.get_document(self.document["document_id"])
        current["sha256"] = "f" * 64
        self.store._save_document(current)
        state = self.reading.state(self.document["document_id"], "alice")
        self.assertTrue(state["stale"])
        self.assertEqual({}, state["locator"])
        self.assertEqual({"page": 2}, state["saved_locator"])

    def test_annotation_kind_quote_and_search_text_are_user_scoped(self):
        row = self.reading.add_annotation(
            self.document["document_id"], "alice", {"page": 1}, "Antwort prüfen", self.version,
            annotation_kind="question", quote="wichtige Passage",
        )
        self.assertEqual("question", row["kind"])
        self.assertIn("wichtige Passage", self.reading.search_text(self.document["document_id"], "alice"))
        self.assertEqual("", self.reading.search_text(self.document["document_id"], "bob"))

    def test_locator_validation_rejects_invalid_pdf_page(self):
        with self.assertRaises(ValueError):
            self.reading.save_progress(
                self.document["document_id"], "alice", {"page": 0}, 0, self.version
            )


class EpubReaderTests(unittest.TestCase):
    def test_epub_is_reflowed_without_active_publisher_html(self):
        book = EpubBook(epub_bytes())
        self.assertEqual("Testbuch", book.metadata()["title"])
        chapter = book.chapter(0)
        self.assertIn("Hallo &amp; sicher.", chapter["html"])
        self.assertNotIn("<script", chapter["html"].casefold())
        self.assertNotIn("alert(1)", chapter["html"])
        self.assertEqual("chapter:c1", chapter["position_anchor"])

    def test_unsafe_zip_member_is_rejected_even_without_extraction(self):
        with self.assertRaisesRegex(ValueError, "unsafe archive path"):
            EpubBook(epub_bytes(unsafe=True))

    def test_encrypted_epub_is_rejected_and_safe_cover_is_bounded(self):
        with self.assertRaisesRegex(ValueError, "encrypted EPUB"):
            EpubBook(epub_bytes(encrypted=True))
        cover = EpubBook(epub_bytes(cover=True)).cover()
        self.assertIsNotNone(cover)
        self.assertEqual("image/png", cover[1])

    def test_font_only_metadata_does_not_open_or_serve_any_embedded_asset(self):
        raw = epub_with_font_metadata()
        original_read = zipfile.ZipFile.read

        def read(archive, entry, *args, **kwargs):
            name = entry.filename if isinstance(entry, zipfile.ZipInfo) else entry
            self.assertFalse(name.endswith((".ttf", ".png")))
            return original_read(archive, entry, *args, **kwargs)

        with patch.object(zipfile.ZipFile, "read", read):
            book = EpubBook(raw)
            self.assertIn("Hallo &amp; sicher.", book.chapter(0)["html"])
            self.assertIsNone(book.cover())

    def test_font_compatibility_fails_closed_for_other_metadata_or_ambiguous_declarations(self):
        latin = "OEBPS/fonts/example.ttf"
        cases = {
            "unknown algorithm": {"marker": font_marker(latin, "urn:example:unknown")},
            "non-font content target": {"marker": font_marker() + font_marker("OEBPS/chapter.xhtml")},
            "missing target": {"marker": font_marker("OEBPS/fonts/absent.ttf")},
            "relative alias": {"marker": font_marker("OEBPS/fonts/./example.ttf")},
            "duplicate marker": {"marker": font_marker() * 2},
            "duplicate declaration": {
                "extra_items": '<item id="another" href="fonts/example.ttf" media-type="font/ttf"/>',
            },
            "archive spelling ambiguity": {"extra_members": {"OEBPS/fonts/Example.ttf": b"font placeholder"}},
            "spine resource listed as font": {"extra_spine": '<itemref idref="embedded"/>'},
            "rights sidecar": {"extra_members": {"META-INF/rights.xml": b"<rights/>"}},
            "ambiguous metadata": {"extra_members": {"META-INF/Encryption.xml": b"<encryption/>"}},
            "unexpected metadata field": {"marker": font_marker().replace("/></enc:CipherData>",
                '><enc:Transforms/></enc:CipherReference></enc:CipherData>')},
        }
        for reason, values in cases.items():
            with self.subTest(reason=reason), self.assertRaises(ValueError):
                EpubBook(epub_with_font_metadata(**values))

    def test_epub_chapter_xml_depth_and_element_count_are_bounded(self):
        deeply_nested = "<html><body>" + "<span>" * 257 + "text" + "</span>" * 257 + "</body></html>"
        with self.assertRaisesRegex(ValueError, "nesting exceeds"):
            EpubBook(epub_bytes(chapter_xml=deeply_nested)).chapter(0)

        many_elements = "<html><body>" + "<span/>" * 50_001 + "</body></html>"
        with self.assertRaisesRegex(ValueError, "too many elements"):
            EpubBook(epub_bytes(chapter_xml=many_elements)).chapter(0)


class ReaderRoutesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        documents = root / "documents"
        documents.mkdir()
        self.saved = {key: app.config.get(key) for key in ("DATABASE", "DOCUMENT_ROOT", "TESTING")}
        self.addCleanup(lambda: app.config.update(self.saved))
        app.config.update(TESTING=True, DATABASE=str(root / "users.sqlite"), DOCUMENT_ROOT=str(documents))
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.execute("INSERT INTO user (username,password,is_admin) VALUES ('admin','unused',1)")
            db.execute("INSERT INTO user (username,password,is_admin) VALUES ('limited','unused',0)")
            db.execute(
                "INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                "SELECT id,'documents',0,CURRENT_TIMESTAMP FROM user WHERE username='limited'"
            )
            db.commit()
            self.admin_id = db.execute("SELECT id FROM user WHERE username='admin'").fetchone()["id"]
            self.limited_id = db.execute("SELECT id FROM user WHERE username='limited'").fetchone()["id"]
        self.documents = documents
        self.document = DocumentStore(documents).import_upload(
            io.BytesIO(epub_bytes(cover=True)), "Testbuch.epub", "admin"
        )
        self.client = app.test_client()
        self.login(self.admin_id)

    def login(self, user_id: int):
        with self.client.session_transaction() as session:
            session["user_id"] = user_id
            session["_csrf_token"] = "x" * 40
            session["simpleoffice_language"] = "de"
        self.headers = {"X-CSRF-Token": "x" * 40}

    def test_shelf_labels_follow_the_language_without_translating_book_data(self):
        from bs4 import BeautifulSoup

        store = DocumentStore(self.documents)
        store.update_metadata(self.document["document_id"], author="admin", attributes={
            "reader_title": "Dokumente", "reader_author": "Notizen",
        })
        doc = store.get_document(self.document["document_id"])
        ReadingStateStore(self.documents).save_progress(
            doc["document_id"], "admin", {"chapter": "0", "anchor": "", "offset": 0},
            50, reader_version(doc),
        )
        url = "/documents/reader"
        query = {"q": "Dokumente", "format": "epub", "status": "reading", "sort": "author"}
        for language, labels in {
            "de": ("Bücherregal", "Lesefortschritt", "Sortierung", "Keine sichtbaren PDF- oder EPUB-Dokumente gefunden."),
            "en": ("Bookshelf", "Reading progress", "Sort by", "No visible PDF or EPUB documents found."),
        }.items():
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.get(url, query_string=query)
                self.assertEqual(200, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                main = page.select_one("#main-content")
                self.assertEqual(labels[0], main.h1.get_text(strip=True))
                self.assertEqual(labels[1], main.select_one('[role="progressbar"]')["aria-label"])
                self.assertEqual(labels[2], main.select_one('label[for="reader-sort"]').get_text(strip=True))
                for name, value in (("format", "epub"), ("status", "reading"), ("sort", "author")):
                    self.assertEqual(value, main.select_one(f'select[name="{name}"] option[selected]')["value"])
                card = main.select_one(f'a[href="{url}/{doc["document_id"]}"]')
                self.assertEqual("Dokumente", card.select_one('h2[translate="no"]').get_text(strip=True))
                self.assertIn("Notizen", [node.get_text(strip=True) for node in card.select('[translate="no"]')])
                self.assertEqual("Dokumente", main.select_one('[role="status"] li [translate="no"]').get_text(strip=True))
                self.assertIn(labels[3], self.client.get(url, query_string={"q": "nonexistent-title"}).get_data(as_text=True))

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_READER_SHELF_BROWSER") == "1",
                         "run on the prepared Chromium runner")
    def test_shelf_language_preserves_titles_and_keyboard_filter(self):
        import threading
        from urllib.parse import parse_qs, urlsplit

        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        doc_id = self.document["document_id"]
        store = DocumentStore(self.documents)
        store.update_metadata(doc_id, author="admin", attributes={
            "reader_title": "Dokumente", "reader_author": "Notizen",
        })
        doc = store.get_document(doc_id)
        ReadingStateStore(self.documents).save_progress(
            doc_id, "admin", {"chapter": "0", "anchor": "", "offset": 0}, 50, reader_version(doc),
        )
        broken = store.import_upload(io.BytesIO(b"not an epub"), "Unreadable.epub", "admin")
        broken_id = broken["document_id"]
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    chromium = pw.chromium.launch()
                    try:
                        for width in (390, 1280):
                            for language, title, progress in (
                                ("de", "Bücherregal", "Lesefortschritt"),
                                ("en", "Bookshelf", "Reading progress"),
                            ):
                                with self.subTest(width=width, language=language):
                                    with self.client.session_transaction() as state:
                                        state["simpleoffice_language"] = language
                                    cookie = self.client.get_cookie(cookie_name)
                                    with chromium.new_context(viewport={"width": width, "height": 850}) as context:
                                        context.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                                        page = context.new_page()
                                        page.goto(origin + "/documents/reader")
                                        page.wait_for_load_state("load")
                                        main = page.locator("#main-content")
                                        expect(main.get_by_role("heading", level=1)).to_have_text(title)
                                        field = main.locator("#reader-q")
                                        field.fill("Dokumente")
                                        with page.expect_navigation():
                                            field.press("Enter")
                                        self.assertEqual(["Dokumente"], parse_qs(urlsplit(page.url).query)["q"])
                                        book = main.locator(f'a[href="/documents/reader/{doc_id}"]')
                                        expect(book.get_by_role("heading", level=2)).to_have_text("Dokumente")
                                        expect(book.get_by_text("Notizen", exact=True)).to_be_visible()
                                        expect(book.get_by_role("progressbar", name=progress)).to_have_attribute("aria-valuenow", "50")
                                        self.assertTrue(page.evaluate(
                                            "document.documentElement.scrollWidth <= window.innerWidth"
                                        ))
                                        # The same locale must persist when an EPUB cannot be opened.
                                        response = page.goto(origin + f"/documents/reader/{broken_id}")
                                        self.assertEqual(422, response.status)
                                        warning = main.get_by_role("alert")
                                        expect(warning.get_by_role("heading", level=1)).to_have_text(
                                            "This document cannot be opened in the Reader" if language == "en"
                                            else "Dokument kann nicht im Reader geöffnet werden"
                                        )
                                        details = main.get_by_role("link", name=(
                                            "Document details" if language == "en" else "Dokumentdetails"
                                        ), exact=True)
                                        original = main.get_by_role("link", name=(
                                            "Open original" if language == "en" else "Original öffnen"
                                        ), exact=True)
                                        expect(original).to_be_visible()
                                        expect(original).to_have_attribute("target", "_blank")
                                        self.assertTrue(page.evaluate(
                                            "document.documentElement.scrollWidth <= window.innerWidth"
                                        ))
                                        main.locator('a[href="/documents/reader"]').focus()
                                        page.keyboard.press("Tab")
                                        expect(details).to_be_focused()
                                        with page.expect_navigation():
                                            details.press("Enter")
                                        self.assertEqual(origin + f"/documents/{broken_id}", page.url)
                    finally:
                        chromium.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_shelf_reader_chapter_progress_and_annotation_roundtrip(self):
        shelf = self.client.get("/documents/reader")
        self.assertEqual(200, shelf.status_code)
        self.assertIn(b"Testbuch", shelf.data)

        page = self.client.get(f"/documents/reader/{self.document['document_id']}")
        self.assertEqual(200, page.status_code)
        self.assertIn(b"Kapitel 1", page.data)

        chapter = self.client.get(f"/documents/reader/{self.document['document_id']}/epub/0")
        self.assertEqual(200, chapter.status_code)
        self.assertIn("Hallo", chapter.get_json()["html"])

        version = reader_version(DocumentStore(self.documents).get_document(self.document["document_id"]))
        progress = self.client.post(
            f"/documents/reader/api/{self.document['document_id']}/progress",
            json={"locator": {"chapter": "0", "anchor": "", "offset": 0}, "percent": 50, "document_version": version},
            headers=self.headers,
        )
        self.assertEqual(200, progress.status_code)
        self.assertEqual(50, progress.get_json()["percent"])

        note = self.client.post(
            f"/documents/reader/api/{self.document['document_id']}/annotations",
            json={"locator": {"chapter": "0", "anchor": "", "offset": 0}, "text": "Merken", "document_version": version},
            headers=self.headers,
        )
        self.assertEqual(201, note.status_code)

        cover = self.client.get(f"/documents/reader/{self.document['document_id']}/cover")
        self.assertEqual(200, cover.status_code)
        self.assertEqual("image/png", cover.mimetype)

        metadata = self.client.post(
            f"/documents/reader/{self.document['document_id']}/metadata",
            data={"title": "Manueller Titel", "author": "Manueller Autor"},
            headers=self.headers,
            follow_redirects=True,
        )
        self.assertEqual(200, metadata.status_code)
        self.assertIn("Manueller Titel", metadata.get_data(as_text=True))

    def test_authenticated_reader_opens_font_only_epub_as_text_with_no_cover(self):
        source = epub_with_font_metadata()
        document = DocumentStore(self.documents).import_upload(io.BytesIO(source), "font-only.epub", "admin")
        reader = f"/documents/reader/{document['document_id']}"
        self.assertEqual(self.client.get(reader).status_code, 200)
        chapter = self.client.get(reader + "/epub/0")
        self.assertEqual(chapter.status_code, 200)
        self.assertIn("Hallo &amp; sicher.", chapter.get_json()["html"])
        self.assertEqual(self.client.get(reader + "/cover").status_code, 404)
        self.assertEqual((self.documents / document["last_path"]).read_bytes(), source)

    def test_personal_book_and_shelf_html_are_private_and_not_stored(self):
        from bs4 import BeautifulSoup
        from reportlab.pdfgen.canvas import Canvas

        data = io.BytesIO()
        pdf = Canvas(data)
        for word in ("First", "Second"):
            pdf.drawString(50, 650, word)
            pdf.showPage()
        pdf.save()
        data.seek(0)
        pdf_book = DocumentStore(self.documents).import_upload(data, "Private-state.pdf", "admin")
        chosen = ((self.document, {"chapter": "c1", "chapter_index": 0, "offset": 0}),
                  (pdf_book, {"page": 2}))
        for document, locator in chosen:
            book_id = document["document_id"]
            version = reader_version(document)
            self.assertEqual(200, self.client.post(
                f"/documents/reader/api/{book_id}/progress",
                json={"locator": locator, "percent": 67, "document_version": version},
                headers=self.headers,
            ).status_code)
            self.assertEqual(201, self.client.post(
                f"/documents/reader/api/{book_id}/annotations",
                json={"locator": locator, "text": "synthetic-personal-note", "document_version": version},
                headers=self.headers,
            ).status_code)
            with self.subTest(book=book_id):
                page = self.client.get(f"/documents/reader/{book_id}")
                self.addCleanup(page.close)
                self.assertEqual(200, page.status_code)
                body = BeautifulSoup(page.data, "html.parser")
                self.assertEqual("67", body.select_one("#reader-root")["data-saved-percent"])
                self.assertIn("synthetic-personal-note", body.get_text())
                self.assertEqual("private, no-store", page.headers.get("Cache-Control"))
        shelf = self.client.get("/documents/reader", query_string={"status": "reading"})
        self.addCleanup(shelf.close)
        self.assertEqual(200, shelf.status_code)
        self.assertIn(b"Private-state", shelf.data)
        self.assertEqual("private, no-store", shelf.headers.get("Cache-Control"))

    def test_reader_uses_epub3_nav_and_epub2_ncx_labels_for_real_chapters(self):
        store = DocumentStore(self.documents)
        for toc_format, labels in (
            ("epub3", ("Vorspann", "Hauptteil")),
            ("ncx", ("Vorspann NCX", "Hauptteil NCX")),
        ):
            document = store.import_upload(
                io.BytesIO(epub_bytes(toc_format=toc_format)),
                f"{toc_format}.epub", "admin",
            )
            response = self.client.get(f"/documents/reader/{document['document_id']}")
            self.assertEqual(200, response.status_code)
            rendered = response.get_data(as_text=True)
            self.assertIn(labels[0], rendered)
            self.assertIn(labels[1], rendered)
            self.assertNotIn("Kapitel 1</button>", rendered)
            self.assertNotIn("Extern", rendered)

            chapter = self.client.get(
                f"/documents/reader/{document['document_id']}/epub/1"
            )
            self.assertEqual(200, chapter.status_code)
            self.assertIn("Zweites Kapitel", chapter.get_json()["html"])
            self.assertEqual(
                404,
                self.client.get(
                    f"/documents/reader/{document['document_id']}/epub/2"
                ).status_code,
            )

    def test_reader_reports_spine_length_even_when_publisher_lists_only_last_chapter(self):
        store = DocumentStore(self.documents)
        for toc_format in ("epub3", "ncx"):
            with self.subTest(toc_format=toc_format):
                document = store.import_upload(
                    io.BytesIO(epub_bytes(toc_format=toc_format, sparse_toc=True)),
                    f"sparse-{toc_format}.epub", "admin",
                )
                url = f"/documents/reader/{document['document_id']}"
                response = self.client.get(url)
                self.assertEqual(200, response.status_code)
                self.assertIn(b'data-chapter-count="2"', response.data)
                self.assertEqual(1, response.data.count(b'data-reader-chapter='))
                self.assertIn(b'data-reader-chapter="1"', response.data)
                self.assertIn("Kapitel Eins", self.client.get(url + "/epub/0").get_json()["html"])
                self.assertIn("Zweites Kapitel", self.client.get(url + "/epub/1").get_json()["html"])
                self.assertEqual(404, self.client.get(url + "/epub/2").status_code)

    def test_broken_optional_epub_navigation_does_not_block_reading(self):
        document = DocumentStore(self.documents).import_upload(
            io.BytesIO(epub_bytes(toc_format="broken-ncx")),
            "broken-navigation.epub", "admin",
        )

        response = self.client.get(f"/documents/reader/{document['document_id']}")

        self.assertEqual(200, response.status_code)
        self.assertIn("Kapitel 1</button>", response.get_data(as_text=True))
        chapter = self.client.get(
            f"/documents/reader/{document['document_id']}/epub/1"
        )
        self.assertEqual(200, chapter.status_code)
        self.assertIn("Zweites Kapitel", chapter.get_json()["html"])

    def test_pdf_reader_offers_protected_grayscale_download_without_changing_source(self):
        from reportlab.pdfgen.canvas import Canvas

        output = io.BytesIO()
        pdf = Canvas(output)
        pdf.drawString(72, 720, "Original PDF")
        pdf.save()
        store = DocumentStore(self.documents)
        document = store.import_upload(io.BytesIO(output.getvalue()), "Source.pdf", "admin")
        original_digest = store.get_document(document["document_id"])["sha256"]
        converted = output.getvalue() + b"-converted"
        with patch(
            "app.pdf_conversion.make_grayscale_searchable_pdf", return_value=converted,
        ):
            response = self.client.post(
                f"/documents/reader/{document['document_id']}/pdf/grayscale",
                headers=self.headers,
            )
        self.assertEqual(200, response.status_code)
        self.assertEqual("application/pdf", response.mimetype)
        self.assertIn("Source-sw-ocr.pdf", response.headers["Content-Disposition"])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual(converted, response.data)
        self.assertEqual(original_digest, store.get_document(document["document_id"])["sha256"])

    def test_pdf_reader_opens_a_pdf_document(self):
        from reportlab.pdfgen.canvas import Canvas

        output = io.BytesIO()
        pdf = Canvas(output)
        pdf.drawString(72, 720, "Reader boundary contract")
        pdf.save()
        document = DocumentStore(self.documents).import_upload(
            io.BytesIO(output.getvalue()), "Boundary.pdf", "admin"
        )
        response = self.client.get(f"/documents/reader/{document['document_id']}")
        self.assertEqual(200, response.status_code)
        self.assertIn(b'data-page-count="1"', response.data)

    def test_grayscale_export_rejects_epub(self):
        response = self.client.post(
            f"/documents/reader/{self.document['document_id']}/pdf/grayscale",
            headers=self.headers,
        )
        self.assertEqual(404, response.status_code)

    def test_shelf_search_matches_indexed_pdf_or_ocr_text_without_rendering_content(self):
        store = DocumentStore(self.documents)
        document = store.get_document(self.document["document_id"])
        document["extracted_text"] = "OCR-Marker Rechnungsnummer SO4M-7821"
        document["text_extraction"] = {"source_sha256": document["sha256"], "status": "completed"}
        store._save_document(document)

        result = self.client.get("/documents/reader?q=SO4M-7821")
        body = result.get_data(as_text=True)
        self.assertEqual(200, result.status_code)
        self.assertIn("Testbuch", body)
        self.assertNotIn("OCR-Marker Rechnungsnummer", body)
        no_match = self.client.get("/documents/reader?q=kein-treffer").get_data(as_text=True)
        self.assertIn("Keine sichtbaren PDF- oder EPUB-Dokumente gefunden.", no_match)

    def test_shelf_does_not_match_old_or_unconfirmed_body_after_book_replacement(self):
        store = DocumentStore(self.documents)
        initial = store.get_document(self.document["document_id"])
        identifier = initial["document_id"]
        old_version = initial["sha256"]
        replaced = store.replace_content(
            identifier, epub_bytes(chapter_xml="<html><body>Replacement chapter</body></html>"),
            "admin", expected_sha256=old_version,
        )
        self.assertNotEqual(old_version, replaced["sha256"])
        replaced["attributes"]["reader_title"] = "Synthetic current shelf title"
        note = self.client.post(f"/documents/reader/api/{identifier}/annotations", headers=self.headers, json={
            "locator": {"chapter": "c1", "chapter_index": 0, "offset": 0},
            "text": "Current private annotation fixture",
            "document_version": reader_version(replaced),
        })
        self.assertEqual(201, note.status_code)
        href = f'href="/documents/reader/{identifier}"'.encode()
        for source, status, extracted, old_image in (
            (old_version, "completed", "LegacyOldBodyOnly", ""),
            (replaced["sha256"], "deferred", "LegacyOldBodyOnly", ""),
            (replaced["sha256"], "completed", "", "LegacyOldBodyOnly"),
            (None, "partial", "LegacyOldBodyOnly", ""),
        ):
            with self.subTest(source=source, status=status, old_image=bool(old_image)):
                replaced.update(extracted_text=extracted, ocr_text=old_image,
                                text_extraction={"source_sha256": source, "status": status})
                store._save_document(replaced)
                search = self.client.get("/documents/reader", query_string={"q": "LegacyOldBodyOnly"})
                self.assertEqual(200, search.status_code)
                self.assertNotIn(href, search.data)
        for query in ("Synthetic current shelf title", "Current private annotation fixture", "Testbuch.epub"):
            with self.subTest(query=query):
                self.assertIn(href, self.client.get("/documents/reader", query_string={"q": query}).data)
        # A subsequent completed or partial current projection remains searchable.
        replaced["extracted_text"] = "CurrentStoredBodyFixture"
        for status in ("completed", "partial"):
            with self.subTest(status=status):
                replaced["text_extraction"] = {"source_sha256": replaced["sha256"], "status": status}
                store._save_document(replaced)
                self.assertIn(href, self.client.get("/documents/reader",
                                                   query_string={"q": "CurrentStoredBodyFixture"}).data)

    @unittest.skipUnless(shutil.which("tesseract") and shutil.which("pdftoppm"), "Needs local OCR tools")
    def test_shelf_still_finds_current_ocr_from_a_real_raster_pdf(self):
        from PIL import Image, ImageDraw, ImageFont
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen.canvas import Canvas

        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 76)
        except OSError:
            self.skipTest("DejaVu Sans is required for the synthetic scan")
        picture = Image.new("RGB", (1450, 800), "white")
        ImageDraw.Draw(picture).text((90, 280), "SHELF OCR BEACON", font=font, fill="black")
        target = io.BytesIO()
        pdf = Canvas(target)
        pdf.drawImage(ImageReader(picture), 40, 190, width=510, height=310)
        pdf.save()
        target.seek(0)
        store = DocumentStore(self.documents)
        photo = store.import_upload(target, "synthetic-scan.pdf", "admin")
        current = store.get_document(photo["document_id"])
        self.assertEqual(current["sha256"], current["text_extraction"]["source_sha256"])
        self.assertIn("OCR BEACON", current["extracted_text"].upper())
        with patch.object(DocumentStore, "_pdf_image_ocr", side_effect=AssertionError("shelf cannot run OCR")):
            response = self.client.get("/documents/reader", query_string={"q": "OCR BEACON"})
        self.assertEqual(200, response.status_code)
        self.assertIn(f'href="/documents/reader/{photo["document_id"]}"'.encode(), response.data)
        self.assertNotIn(b"SHELF OCR BEACON", response.data)

    def test_invalid_epub_returns_reader_error_not_server_error(self):
        broken = DocumentStore(self.documents).import_upload(
            io.BytesIO(b"not a zip"), "broken.epub", "admin"
        )
        page = self.client.get(f"/documents/reader/{broken['document_id']}")
        self.assertEqual(422, page.status_code)
        self.assertIn("nicht im Reader", page.get_data(as_text=True))

    def test_reader_error_labels_follow_the_selected_language(self):
        from bs4 import BeautifulSoup

        store = DocumentStore(self.documents)
        doc = store.import_upload(io.BytesIO(b"not an epub"), "Unreadable.epub", "admin")
        doc_id = doc["document_id"]
        before = store.get_document(doc_id)
        for language, heading, reason, actions in (
            ("de", "Dokument kann nicht im Reader geöffnet werden",
             "Das Dokument konnte nicht sicher verarbeitet werden", ("Dokumentdetails", "Original öffnen")),
            ("en", "This document cannot be opened in the Reader",
             "This document could not be processed safely", ("Document details", "Open original")),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.get(f"/documents/reader/{doc_id}")
                self.assertEqual(422, response.status_code)
                page = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(language, page.html["lang"])
                main = page.select_one("#main-content")
                self.assertEqual(heading, main.h1.get_text(strip=True))
                self.assertIn(reason, main.select_one('[role="alert"]').get_text(" ", strip=True))
                detail, original = main.select(".btn")
                self.assertEqual(actions, (detail.get_text(strip=True), original.get_text(strip=True)))
                self.assertEqual(f"/documents/{doc_id}", detail["href"])
                self.assertIn(doc_id, original["href"])
                self.assertEqual({"noopener", "noreferrer"}, set(original["rel"]))
        self.assertEqual(before, store.get_document(doc_id))

    def test_reader_api_does_not_return_internal_validation_error_text(self):
        version = reader_version(DocumentStore(self.documents).get_document(
            self.document["document_id"],
        ))
        secret = "private internal path /srv/private/reader-state.json"
        with patch("app.reader_routes._reading") as reading:
            reading.return_value.save_progress.side_effect = ValueError(secret)
            progress = self.client.post(
                f"/documents/reader/api/{self.document['document_id']}/progress",
                json={"locator": {"chapter": "0"}, "percent": 5, "document_version": version},
                headers=self.headers,
            )
            reading.return_value.add_annotation.side_effect = ValueError(secret)
            annotation = self.client.post(
                f"/documents/reader/api/{self.document['document_id']}/annotations",
                json={"locator": {"chapter": "0"}, "text": "Note", "document_version": version},
                headers=self.headers,
            )

        self.assertEqual(400, progress.status_code)
        self.assertEqual("Ungültige Leseposition oder Fortschrittsangabe.", progress.json["error"])
        self.assertNotIn(secret, progress.get_data(as_text=True))
        self.assertEqual(400, annotation.status_code)
        self.assertEqual("Ungültige Leseposition oder Anmerkung.", annotation.json["error"])
        self.assertNotIn(secret, annotation.get_data(as_text=True))

    def test_reader_api_keeps_document_version_conflicts_as_safe_409(self):
        version = reader_version(DocumentStore(self.documents).get_document(
            self.document["document_id"],
        ))
        with patch("app.reader_routes._reading") as reading:
            reading.return_value.save_progress.side_effect = ReaderVersionChanged(
                "document version changed",
            )
            response = self.client.post(
                f"/documents/reader/api/{self.document['document_id']}/progress",
                json={"locator": {"chapter": "0"}, "percent": 5, "document_version": version},
                headers=self.headers,
            )

        self.assertEqual(409, response.status_code)
        self.assertEqual(
            "Das Dokument wurde geändert. Bitte lade den Reader neu.",
            response.json["error"],
        )

    def test_reader_page_does_not_render_internal_parse_errors(self):
        secret = "private parser path /srv/private/documents/source.epub"
        with patch("app.reader_routes._verified_bytes", side_effect=OSError(secret)):
            response = self.client.get(
                f"/documents/reader/{self.document['document_id']}",
            )

        self.assertEqual(422, response.status_code)
        self.assertNotIn(secret, response.get_data(as_text=True))
        self.assertIn(
            "Das Dokument konnte nicht sicher verarbeitet werden und wird nicht im Reader angezeigt.",
            response.get_data(as_text=True),
        )

    def test_terminal_timeout_is_visible_once_and_allows_explicit_retry(self):
        from bs4 import BeautifulSoup
        from reportlab.pdfgen.canvas import Canvas

        source = io.BytesIO()
        pdf = Canvas(source)
        pdf.drawString(40, 650, "Synthetic PDF export")
        pdf.save()
        original = source.getvalue()
        document = DocumentStore(self.documents).import_upload(io.BytesIO(original), "Retry.pdf", "admin")
        route = f"/documents/reader/{document['document_id']}"
        path = route + "/pdf/grayscale"
        original_run = subprocess.run
        for language, wording in (("de", "Zeitlimit überschritten"), ("en", "took too long")):
            with self.subTest(language=language):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = language
                failure = subprocess.TimeoutExpired(["/fixture/synthetic-private-tool"], 900, stderr="private contents")
                attempts = []

                def timeout_only_conversion(command, *args, **kwargs):
                    if str(command[0]) == "/fixture/gs":
                        attempts.append(kwargs["timeout"])
                        raise failure
                    return original_run(command, *args, **kwargs)

                with (
                    patch("app.pdf_conversion.shutil.which", side_effect=lambda name: "/fixture/" + name),
                    patch("app.pdf_conversion.subprocess.run", side_effect=timeout_only_conversion),
                    patch("app.reader_routes.audit") as audit,
                ):
                    result = self.client.post(path, headers=self.headers, follow_redirects=True)
                    self.assertEqual(200, result.status_code)
                    self.assertEqual((302,), tuple(step.status_code for step in result.history))
                    page = BeautifulSoup(result.data, "html.parser")
                    notice = page.select_one('[data-reader-feedback][role="alert"]')
                    self.assertIsNotNone(notice)
                    self.assertIn(wording, notice.get_text())
                    self.assertNotIn("synthetic-private-tool", page.get_text())
                    self.assertNotIn("private contents", page.get_text())
                    self.assertIsNotNone(page.select_one(f'form[action="{path}"] button'))
                    self.assertNotIn("Content-Disposition", result.headers)
                    self.assertIsNone(BeautifulSoup(self.client.get(route).data, "html.parser")
                                      .select_one("[data-reader-feedback]"))
                    self.assertEqual([900], attempts)
                    self.assertNotIn("document_reader_pdf_grayscale_export",
                                     [call.args[0] for call in audit.call_args_list])
        self.assertEqual(original, (self.documents / document["last_path"]).read_bytes())

    def test_grayscale_pdf_flash_does_not_include_conversion_error_details(self):
        document = DocumentStore(self.documents).import_upload(
            io.BytesIO(b"%PDF-1.4\nreader"), "Conversion.pdf", "admin",
        )
        secret = "private converter path /srv/private/tmp/conversion.pdf"
        for failure in (ValueError(secret), OSError(secret), RuntimeError(secret)):
            with self.subTest(error=type(failure).__name__):
                with patch(
                    "app.reader_routes._verified_bytes", return_value=b"pdf",
                ), patch(
                    "app.pdf_conversion.make_grayscale_searchable_pdf",
                    side_effect=failure,
                ):
                    response = self.client.post(
                        f"/documents/reader/{document['document_id']}/pdf/grayscale",
                        headers=self.headers,
                    )
                self.assertEqual(302, response.status_code)
                with self.client.session_transaction() as session:
                    messages = [message for _category, message in session.get("_flashes", [])]
                    session.pop("_flashes", None)
                self.assertTrue(messages)
                self.assertNotIn(secret, " ".join(messages))

    def test_epub_chapter_with_excessive_xml_depth_fails_closed(self):
        deeply_nested = "<html><body>" + "<span>" * 257 + "text" + "</span>" * 257 + "</body></html>"
        document = DocumentStore(self.documents).import_upload(
            io.BytesIO(epub_bytes(chapter_xml=deeply_nested)),
            "deeply-nested.epub", "admin",
        )
        response = self.client.get(
            f"/documents/reader/{document['document_id']}/epub/0",
        )
        self.assertEqual(404, response.status_code)

    def test_direct_unknown_reader_document_fails_closed(self):
        self.assertEqual(404, self.client.get("/documents/reader/not-a-document").status_code)
        self.assertEqual(404, self.client.get("/documents/reader/not-a-document/epub/0").status_code)

    def test_document_feature_permission_blocks_reader(self):
        self.login(self.limited_id)
        self.assertEqual(403, self.client.get("/documents/reader").status_code)


class EpubReaderFrontendTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend tests")
    def test_epub_navigation_keeps_display_and_locator_in_sync(self):
        script = Path(__file__).with_name("document_reader_navigation.test.cjs")
        result = subprocess.run(
            [shutil.which("node"), "--test", str(script)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend tests")
    def test_annotation_deletion_requires_confirmation(self):
        script = Path(__file__).with_name("document_reader_delete.test.cjs")
        result = subprocess.run(
            [shutil.which("node"), "--test", str(script)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend tests")
    def test_pdf_search_validates_the_entire_result_window(self):
        script = Path(__file__).with_name("document_reader_find.test.cjs")
        result = subprocess.run(
            [shutil.which("node"), "--test", str(script)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend tests")
    def test_native_pdf_render_queue_preserves_latest_selection(self):
        script = Path(__file__).with_name("document_reader_render_queue.test.cjs")
        result = subprocess.run(
            [shutil.which("node"), "--test", str(script)],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)


class AndroidPdfReaderContractTests(unittest.TestCase):
    def test_native_renderer_is_bounded_loopback_only_and_async_bridge_is_present(self):
        root = Path(__file__).resolve().parents[1]
        renderer = (root / "android/apk/app/src/main/java/de/simpleoffice4me/android/AndroidPdfRenderer.java").read_text(encoding="utf-8")
        activity = (root / "android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("PdfRenderer", renderer)
        self.assertIn("MAX_PDF_BYTES", renderer)
        self.assertEqual(1024 * 1024 * 1024, MAX_PDF_BYTES)
        self.assertIn("1024L * 1024L * 1024L", renderer)
        self.assertIn('"127.0.0.1".equals(host)', renderer)
        self.assertIn('url.getPort() != 8765', renderer)
        self.assertIn("CookieManager.getInstance().getCookie", renderer)
        self.assertIn("pdfRenderSlots = new Semaphore(2)", activity)
        self.assertIn("requestPdfRender", activity)
        self.assertIn("window.SimpleOfficePdf", activity)


if __name__ == "__main__":
    unittest.main()

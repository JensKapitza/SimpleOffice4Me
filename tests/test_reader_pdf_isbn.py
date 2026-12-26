"""Tests for bounded, read-only ISBN extraction."""
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from app import app
from app import db as database
from app.document_store import DocumentStore
from app.reader_pdf_isbn import boundary_isbn_candidates, inspect_reader_pdf_isbn
from app.reading_store import reader_version
from app.reader_speech_text import MAX_READ_ALOUD_PDF_BYTES, ReadAloudError, pdf_page_text
from tests.http_api_fixture import PublicHttpTestCase

def write_pdf(path, texts, *, ballast=0):
    stream = io.BytesIO()
    doc = canvas.Canvas(stream)
    for lines in texts:
        for index, line in enumerate(lines):
            doc.drawString(40, 750 - 20 * index, line)
        doc.showPage()
    doc.save()
    source = PdfReader(stream)
    pdf = PdfWriter()
    pdf.append(source)
    if ballast:
        pdf.add_attachment("synthetic-ballast.bin", b"\x00" * ballast)
    with path.open("wb") as target:
        pdf.write(target)


class BoundaryProbe(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "document.pdf"

    def test_large_valid_pdf_only_looks_at_first_and_last_page(self):
        write_pdf(self.path, [["Front cover; no number"], ["ISBN 9780131103627"], [
            "ISBN 0-306-40615-2", "Print ISBN 9780306406157", "EPUB ISBN 9780140328721",
            "Invalid checksum 9780306406158",
        ]], ballast=14 * 1024 * 1024)
        self.assertGreater(self.path.stat().st_size, 12 * 1024 * 1024)
        self.assertLess(self.path.stat().st_size, MAX_READ_ALOUD_PDF_BYTES)
        with patch("app.reader_pdf_isbn.pdf_page_text", wraps=pdf_page_text) as extract:
            info = boundary_isbn_candidates(self.path)
        self.assertEqual(info, {
            "pages": [{"page": 1, "state": "inspected"}, {"page": 3, "state": "inspected"}],
            "candidates": [
                {"isbn": "9780306406157", "pages": [3], "source": "pdf_text"},
                {"isbn": "9780140328721", "pages": [3], "source": "pdf_text"},
            ],
        })
        self.assertEqual([x.args[1] for x in extract.call_args_list], [1, 3])

    def test_one_page_checked_once_and_missing_extractor_is_not_not_found(self):
        write_pdf(self.path, [["Footer", "ISBN 9780140328721"]])
        with patch("app.reader_pdf_isbn.pdf_page_text", wraps=pdf_page_text) as extract:
            self.assertEqual(boundary_isbn_candidates(self.path)["candidates"],
                             [{"isbn": "9780140328721", "pages": [1], "source": "pdf_text"}])
            self.assertEqual(extract.call_count, 1)
        with patch("app.reader_pdf_isbn.pdf_page_text", side_effect=ReadAloudError("pdf_extractor_unavailable", 503)):
            self.assertEqual(boundary_isbn_candidates(self.path), {
                "pages": [{"page": 1, "state": "unavailable", "reason": "pdf_extractor_unavailable"}],
                "candidates": [],
            })

    def test_image_only_isbn_with_native_footer_yields_no_native_candidate(self):
        canvas_pdf = canvas.Canvas(str(self.path))
        canvas_pdf.drawString(40, 750, "Front cover")
        canvas_pdf.showPage()
        image = Image.new("RGB", (380, 90), "white")
        ImageDraw.Draw(image).text((20, 20), "ISBN 9780140328721", fill="black")
        canvas_pdf.drawImage(ImageReader(image), 40, 600)
        canvas_pdf.drawString(40, 65, "Publisher footer")
        canvas_pdf.showPage()
        canvas_pdf.save()
        self.assertIn("Publisher footer", pdf_page_text(self.path, 2))
        self.assertEqual(boundary_isbn_candidates(self.path), {
            "pages": [{"page": 1, "state": "inspected"}, {"page": 2, "state": "inspected"}],
            "candidates": [],
        })

    def test_pypdf_fallback_runs_without_any_poppler_command(self):
        write_pdf(self.path, [["Front cover"], ["ISBN 9780140328721"]])
        with patch("app.reader_speech_text.shutil.which", return_value=None):
            data = boundary_isbn_candidates(self.path)
        self.assertEqual(data["candidates"], [{"isbn": "9780140328721", "pages": [2], "source": "pdf_text"}])

    def test_return_partial_hits_with_explicit_reason(self):
        write_pdf(self.path, [["ISBN 9780140328721"], ["Last page"]])
        with patch("app.reader_pdf_isbn.pdf_page_text", side_effect=(
            "ISBN 9780140328721", ReadAloudError("read_aloud_timeout", 503),
        )):
            data = boundary_isbn_candidates(self.path)
        self.assertEqual(data["pages"][1], {"page": 2, "state": "unavailable", "reason": "read_aloud_timeout"})
        self.assertEqual(data["candidates"][0]["pages"], [1])

    def test_search_budget_is_reported_instead_of_not_found(self):
        write_pdf(self.path, [["Front cover"]])
        with patch("app.reader_pdf_isbn.pdf_page_text", return_value="x" * 20_001):
            self.assertEqual(boundary_isbn_candidates(self.path), {
                "pages": [{"page": 1, "state": "limited"}], "candidates": [],
            })

    def test_encrypted_pdf_is_not_mistaken_for_an_empty_result(self):
        writer = PdfWriter()
        writer.add_blank_page(150, 150)
        writer.encrypt("synthetic-demo-password")
        with self.path.open("wb") as target:
            writer.write(target)
        with self.assertRaises(ReadAloudError) as found:
            boundary_isbn_candidates(self.path)
        self.assertEqual(found.exception.code, "pdf_text_unavailable")

    def test_oversize_stops_before_pdf_analysis(self):
        with self.path.open("wb") as file:
            file.truncate(MAX_READ_ALOUD_PDF_BYTES + 1)
        with patch("app.reader_speech_text.bounded_tool_output") as run:
            with self.assertRaises(ReadAloudError) as found:
                boundary_isbn_candidates(self.path)
            self.assertEqual(found.exception.code, "document_too_large")
            run.assert_not_called()


class ReaderIsbnRouteTests(unittest.TestCase):
    csrf = "isbn-reader-synthetic-csrf-token"

    def setUp(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        root = Path(state.name)
        documents = root / "documents"
        documents.mkdir()
        config = {"DATABASE": str(root / "auth.sqlite"), "DOCUMENT_ROOT": str(documents),
                  "TESTING": True, "TEST_CSRF_PROTECTION": True}
        self.addCleanup(app.config.update, {key: app.config.get(key) for key in config})
        app.config.update(config)
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.executemany("INSERT INTO user (username,password,is_admin) VALUES (?,'unused',?)",
                           [("admin", 1), ("member", 0), ("limited", 0)])
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                       "SELECT id,'documents',0,CURRENT_TIMESTAMP FROM user WHERE username='limited'")
            db.commit()
            self.users = {row["username"]: row["id"] for row in db.execute("SELECT id,username FROM user")}
        self.store = DocumentStore(documents)
        self.client = app.test_client()
        self.login("admin")

    def login(self, user):
        with self.client.session_transaction() as session:
            session["user_id"] = self.users[user]
            session["_csrf_token"] = self.csrf
            session["simpleoffice_language"] = "de"

    def document(self, name, data):
        return self.store.import_upload(io.BytesIO(data), name, "admin")

    @staticmethod
    def pdf_bytes(text):
        output = io.BytesIO()
        pdf = canvas.Canvas(output)
        pdf.drawString(40, 750, text)
        pdf.save()
        return output.getvalue()

    def _post_isbn(self, document, *, version=None, csrf=True, extra=None):
        data = {"document_version": reader_version(document) if version is None else version}
        if csrf:
            data["_csrf_token"] = self.csrf
        return self.client.post(f"/documents/reader/{document['document_id']}/pdf/isbn",
                                data={**data, **(extra or {})})

    def test_pdf_isbn_uses_the_reader_form_and_does_not_change_the_document(self):
        output = io.BytesIO()
        pdf = canvas.Canvas(output)
        pdf.drawString(40, 750, "First page")
        pdf.showPage()
        pdf.drawString(40, 750, "ISBN 9780131103627")
        pdf.showPage()
        pdf.drawString(40, 750, "ISBN 9780306406157")
        pdf.save()
        doc = self.document("book.pdf", output.getvalue())
        opened = self.client.get(f"/documents/reader/{doc['document_id']}")
        book_html = opened.get_data(as_text=True)
        self.assertIn("ISBN im PDF suchen", book_html)
        action = f"/documents/reader/{doc['document_id']}/pdf/isbn"
        form = book_html.split(f'action="{action}"', 1)[1].split("</form>", 1)[0]
        self.assertIn(f'name="_csrf_token" value="{self.csrf}"', form)
        self.assertIn(f'name="document_version" value="{reader_version(doc)}"', form)
        before = self.store.get_document(doc["document_id"])
        with patch("app.reader_routes.inspect_reader_pdf_isbn", wraps=inspect_reader_pdf_isbn) as inspect:
            result = self._post_isbn(doc)
        self.assertEqual(200, result.status_code)
        self.assertEqual("private, no-store", result.headers.get("Cache-Control"))
        self.assertEqual("no-referrer", result.headers.get("Referrer-Policy"))
        html = result.get_data(as_text=True)
        self.assertIn('id="reader-isbn-back"', html)
        self.assertIn(f'href="/documents/reader/{doc["document_id"]}">Zurück zum Reader</a>', html)
        self.assertIn("9780306406157", html)
        self.assertIn("Seite 3", html)
        self.assertNotIn("9780131103627", html)
        self.assertEqual(before, self.store.get_document(doc["document_id"]))
        inspect.assert_called_once()

    def test_search_selected_isbn_in_library_is_exact_and_read_only(self):
        from app.object_store import ObjectStore

        doc = self.document("book.pdf", self.pdf_bytes("ISBN 9780306406157"))
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        items = [
            {"name": "Correct edition", "type": "book", "fields": {"isbn": "0-306-40615-2"}},
            {"name": "Other copy", "type": "book", "identifier": "9780306406157"},
            {"name": "Title only 9780306406157", "type": "book"},
            {"name": "Other edition", "type": "book", "identifier": "9780306406157",
             "fields": {"isbn": "9780306406164"}},
            {"name": "Not a book", "type": "device", "fields": {"isbn": "9780306406157"}},
        ]
        for item in items:
            objects.create(item, "admin")
        result = self._post_isbn(doc)
        self.assertIn(b'action="/library/isbn-lookup"', result.data)
        self.assertIn(b'name="isbn" value="9780306406157"', result.data)
        before = objects.objects()
        url = "/library/isbn-lookup"
        result = self.client.post(url, data={"isbn": "9780306406157", "_csrf_token": self.csrf})
        self.assertEqual(200, result.status_code)
        self.assertEqual("private, no-store", result.headers.get("Cache-Control"))
        for name in (b"Correct edition", b"Other copy"):
            self.assertIn(name, result.data)
        for name in (b"Title only", b"Other edition", b"Not a book"):
            self.assertNotIn(name, result.data)
        self.assertEqual(before, objects.objects())
        self.assertEqual(400, self.client.post(url, data={
            "isbn": "9780306406158", "_csrf_token": self.csrf,
        }).status_code)
        self.assertEqual(403, self.client.post(url, data={"isbn": "9780306406157"}).status_code)
        self.login("limited")
        self.assertEqual(403, self.client.post(url, data={
            "isbn": "9780306406157", "_csrf_token": self.csrf,
        }).status_code)

    def test_isbn_lookup_links_to_library_and_reader_without_carrying_isbn(self):
        from bs4 import BeautifulSoup
        self.document("navigation-demo.pdf", self.pdf_bytes("Synthetic navigation fixture"))

        for language, catalog_label, reader_label in (
            ("de", "Bibliothek öffnen", "Reader-Bücherregal öffnen"),
            ("en", "Open library", "Open Reader bookshelf"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                result = self.client.post("/library/isbn-lookup", data={
                    "isbn": "9780306406157", "_csrf_token": self.csrf,
                })
                self.assertEqual(200, result.status_code)
                self.assertEqual("private, no-store", result.headers.get("Cache-Control"))
                links = {link.get_text(strip=True): link["href"] for link in
                         BeautifulSoup(result.data, "html.parser").select("main a[href]")}
                for label, destination in ((catalog_label, "/library"),
                                           (reader_label, "/documents/reader")):
                    self.assertEqual(destination, links[label])
                    self.assertEqual(200, self.client.get(destination).status_code)
        self.login("limited")
        self.assertEqual(403, self.client.get("/documents/reader").status_code)
        self.assertEqual(403, self.client.post("/library/isbn-lookup", data={
            "isbn": "9780306406157", "_csrf_token": self.csrf,
        }).status_code)

    def test_isbn_lookup_displays_legacy_book_without_creating_a_sequence(self):
        import json

        from bs4 import BeautifulSoup
        from app.object_store import ObjectStore

        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        item = objects.create({"type": "book", "name": "Legacy example", "identifier": "9780306406157"}, "admin")
        path = objects.directory / f'{item["object_id"]}.json'
        legacy = json.loads(path.read_bytes())
        legacy.pop("sequence_id")
        path.write_text(json.dumps(legacy), encoding="utf-8")

        def snapshot():
            return {
                path: path.read_bytes()
                for root in (objects.directory, objects.history.root)
                for path in root.rglob("*.json")
            }

        before = snapshot()
        self.assertIn(path, before)
        response = self.client.post("/library/isbn-lookup", data={"isbn": "9780306406157", "_csrf_token": self.csrf})
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        link = page.select_one(f'#main-content li a[href$="{item["object_id"]}"]')
        self.assertIsNotNone(link)
        self.assertEqual("Legacy example", link.get_text(strip=True))
        self.assertEqual(before, snapshot())

    def test_pdf_isbn_labels_follow_the_session_language(self):
        doc = self.document("localized.pdf", self.pdf_bytes("ISBN 9780306406157"))
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "en"
        prefix = f"/documents/reader/{doc['document_id']}"
        self.assertIn("Find ISBN in PDF", self.client.get(prefix).get_data(as_text=True))
        html = self._post_isbn(doc).get_data(as_text=True)
        for label in ("Back to Reader", "Find ISBN in PDF", "Page 1", "Show recognized text"):
            self.assertIn(label, html)
        self.assertNotIn("Zurück zum Reader", html)

    def test_pdf_isbn_rejects_stale_extra_fields_and_private_sources_before_parsing(self):
        doc = self.document("book.pdf", self.pdf_bytes("first document"))
        private = self.document("private.pdf", self.pdf_bytes("second document"))
        self.store.update_metadata(private["document_id"], author="admin", attributes={
            "chat_attachment": {"visibility": "chat", "allowed_local_users": ["another-member"]},
        })
        with patch("app.reader_routes.inspect_reader_pdf_isbn") as inspect:
            self.assertEqual(403, self._post_isbn(doc, csrf=False).status_code)
            self.assertEqual(409, self._post_isbn(doc, version="sha256:stale:v1").status_code)
            self.assertEqual(400, self._post_isbn(doc, extra={"page": "2"}).status_code)
            self.login("member")
            self.assertEqual(404, self._post_isbn(private, version="stale").status_code)
            self.login("limited")
            self.assertEqual(403, self._post_isbn(doc).status_code)
        inspect.assert_not_called()

    def test_pdf_isbn_does_not_return_candidates_after_visibility_changes(self):
        doc = self.document("book.pdf", self.pdf_bytes("first document"))
        self.login("member")

        def revoke(*args, **kwargs):
            self.store.update_metadata(doc["document_id"], author="admin", attributes={
                "chat_attachment": {"visibility": "chat", "allowed_local_users": ["another-member"]},
            })
            return {"pages": [], "candidates": [{"isbn": "9780306406157", "pages": [1]}]}

        with patch("app.reader_routes.inspect_reader_pdf_isbn", side_effect=revoke):
            result = self._post_isbn(doc)
        self.assertEqual(404, result.status_code)
        self.assertNotIn("9780306406157", result.get_data(as_text=True))


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_READER_ISBN_BROWSER") == "1", "Chromium Reader ISBN gate")
class ReaderIsbnBrowserTests(PublicHttpTestCase):
    def test_mobile_reader_form_locates_isbn_on_last_page_of_large_pdf(self):
        from playwright.sync_api import expect, sync_playwright
        from app.object_store import ObjectStore
        from tests.test_inventory_work_hub_browser import app_origin

        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        entry = objects.create({"type": "book", "name": "Harbor Geometry",
                                "fields": {"isbn": "0-306-40615-2"}}, "owner")
        objects.create({"type": "book", "name": "Title only 9780306406157"}, "owner")
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "isbn-fixture.pdf"
            write_pdf(source, [["First page"], ["ISBN 9780131103627"], ["ISBN 9780306406157"]],
                      ballast=14 * 1024 * 1024)
            self.assertGreater(source.stat().st_size, 12 * 1024 * 1024)
            store = DocumentStore(app.config["DOCUMENT_ROOT"])
            with source.open("rb") as stream:
                doc = store.import_upload(stream, "isbn-fixture.pdf", "owner")
        prefix = f"/documents/reader/{doc['document_id']}"
        screenshot_dir = os.getenv("SIMPLEOFFICE_READER_ISBN_SCREENSHOTS")
        with app_origin(drain_requests=True) as origin, sync_playwright() as playwright:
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
                page.goto(origin + prefix, wait_until="domcontentloaded")
                english = page.locator("html").get_attribute("lang") == "en"
                search_label = "Find ISBN in PDF" if english else "ISBN im PDF suchen"
                search = page.get_by_role("button", name=search_label, exact=True)
                expect(search).to_be_visible()
                if screenshot_dir:
                    Path(screenshot_dir).mkdir(parents=True, exist_ok=True)
                    search.scroll_into_view_if_needed()
                    page.screenshot(path=str(Path(screenshot_dir) / "01-reader-search.png"))
                with page.expect_navigation(wait_until="domcontentloaded") as response:
                    search.press("Enter")
                self.assertEqual(response.value.status, 200)
                expect(page).to_have_url(origin + prefix + "/pdf/isbn")
                result = page.locator("#main-content")
                expect(result.get_by_role("heading", name=search_label)).to_be_visible()
                expect(result.get_by_text("9780306406157", exact=True)).to_have_count(1)
                expect(result.get_by_text("Page 3" if english else "Seite 3", exact=False)).to_be_visible()
                expect(result.get_by_text("9780131103627", exact=True)).to_have_count(0)
                for width in (320, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    self.assertLessEqual(result.evaluate("el => el.scrollWidth"), width)
                if screenshot_dir:
                    page.screenshot(path=str(Path(screenshot_dir) / "02-isbn-result.png"))
                back = result.locator("a#reader-isbn-back")
                expect(back).to_be_visible()
                expect(back).to_have_attribute("href", prefix)
                expect(back).to_have_accessible_name("Back to Reader" if english else "Zurück zum Reader")
                with page.expect_navigation(wait_until="domcontentloaded"):
                    back.click()
                expect(page).to_have_url(origin + prefix)
                expect(page.get_by_role("button", name=search_label, exact=True)).to_be_visible()
                with page.expect_navigation(wait_until="domcontentloaded"):
                    page.get_by_role("button", name=search_label, exact=True).press("Enter")
                label = "Search library for ISBN" if english else "ISBN im Bücherregal suchen"
                with page.expect_navigation(wait_until="domcontentloaded") as response:
                    page.get_by_role("button", name=f"{label} 9780306406157", exact=True).press("Enter")
                self.assertEqual(200, response.value.status)
                expect(page).to_have_url(origin + "/library/isbn-lookup")
                lookup = page.locator("#main-content")
                heading = "ISBN in library" if english else "ISBN im Bücherregal"
                expect(lookup.get_by_role("heading", name=heading, exact=True)).to_be_visible()
                book = lookup.get_by_role("link", name=f"Harbor Geometry · #{entry['display_id']}", exact=True)
                expect(book).to_be_visible()
                self.assertIn(entry["object_id"], book.get_attribute("href"))
                expect(lookup.get_by_text("Title only", exact=False)).to_have_count(0)
                for width in (320, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    self.assertLessEqual(lookup.evaluate("el => el.scrollWidth"), width)
                if screenshot_dir:
                    page.screenshot(path=str(Path(screenshot_dir) / "03-library-lookup.png"))
                catalog_link = lookup.get_by_role(
                    "link", name="Open library" if english else "Bibliothek öffnen", exact=True,
                )
                shelf_link = lookup.get_by_role(
                    "link", name="Open Reader bookshelf" if english else "Reader-Bücherregal öffnen", exact=True,
                )
                expect(catalog_link).to_have_attribute("href", "/library")
                expect(shelf_link).to_have_attribute("href", "/documents/reader")
                catalog_link.focus()
                catalog_link.press("Tab")
                expect(shelf_link).to_be_focused()
                with page.expect_navigation(wait_until="domcontentloaded"):
                    shelf_link.press("Enter")
                expect(page).to_have_url(origin + "/documents/reader")
            finally:
                browser.close()

    def test_mobile_ocr_isbn_follows_current_page_once_per_click(self):
        from playwright.sync_api import expect, sync_playwright
        from tests.test_inventory_work_hub_browser import app_origin

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "ocr-fixture.pdf"
            write_pdf(source, [["First synthetic page"], ["Second synthetic page"]])
            with source.open("rb") as stream:
                doc = DocumentStore(app.config["DOCUMENT_ROOT"]).import_upload(stream, "ocr-fixture.pdf", "owner")
        prefix = f"/documents/reader/{doc['document_id']}"
        ocr_responses = ["Erste Probe ISBN 9783161484100", "Zweite Probe ISBN 9780131103627"]
        with (
            patch("app.reader_routes.android_pdf_ocr.configured", return_value=True),
            patch("app.reader_routes.android_pdf_ocr.recognize", side_effect=ocr_responses) as recognize,
            app_origin(drain_requests=True) as origin,
            sync_playwright() as playwright,
        ):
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
                page.goto(origin + prefix, wait_until="domcontentloaded")
                ocr_url = origin + prefix + "/pdf/ocr-text"
                button = page.locator("[data-speech-ocr-text]")
                position = page.locator("[data-reader-position]")
                preview = page.locator("[data-speech-ocr-isbn]")
                values = page.locator("[data-speech-ocr-isbn-values]")
                output = page.locator("[data-speech-ocr-output]")
                status = page.locator("[data-speech-status]")
                english = page.locator("html").get_attribute("lang") == "en"
                count_text = "1 ISBN suggestion." if english else "1 ISBN-Vorschlag."
                self.assertEqual(0, recognize.call_count)
                for number, isbn in enumerate(("9783161484100", "9780131103627"), start=1):
                    expect(position).to_have_value(str(number))
                    expect(button).to_be_enabled()
                    with page.expect_response(ocr_url) as pending:
                        button.press("Enter")
                    response = pending.value
                    self.assertEqual(200, response.status)
                    self.assertEqual(number, response.request.post_data_json["page"])
                    self.assertEqual([isbn], response.json()["isbns"])
                    expect(preview).to_be_visible()
                    expect(values).to_have_text(isbn)
                    expect(status).to_contain_text(count_text)
                    expect(status).not_to_contain_text(isbn)
                    self.assertIn(ocr_responses[number - 1], output.input_value())
                    self.assertEqual(number, recognize.call_count)
                    if number == 1:
                        page.locator("[data-reader-next]").click()
                        expect(position).to_have_value("2")
                        expect(preview).to_be_hidden()
                        expect(values).to_have_text("")
                        expect(status).not_to_contain_text(count_text)
                        self.assertEqual(1, recognize.call_count)
                self.assertEqual([1, 2], [call.args[1] for call in recognize.call_args_list])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()

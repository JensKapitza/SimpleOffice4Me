"""End-to-end HTTP regressions for literal search in the PDF Reader."""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops
from reportlab.pdfgen import canvas

from app import android_pdf_ocr, app
from app import db as database
from app.document_store import DocumentStore
from app.reading_store import ReadingStateStore, reader_version


class ReaderPdfFindTests(unittest.TestCase):
    csrf = "reader-pdf-find-fixture-token-over-32-characters"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "documents"
        self.root.mkdir()
        saved = {key: app.config.get(key) for key in (
            "DATABASE", "DOCUMENT_ROOT", "TESTING", "TEST_CSRF_PROTECTION",
        )}
        self.addCleanup(app.config.update, saved)
        app.config.update(DATABASE=str(Path(temporary.name) / "auth.sqlite"), DOCUMENT_ROOT=str(self.root),
                          TESTING=True, TEST_CSRF_PROTECTION=True)
        with app.app_context():
            database.ensure_auth_database()
            db = database.get_db()
            db.executemany("INSERT INTO user (username,password,is_admin) VALUES (?,'unused',?)",
                           [("admin", 1), ("member", 0), ("limited", 0)])
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) "
                       "SELECT id,'documents',0,CURRENT_TIMESTAMP FROM user WHERE username='limited'")
            db.commit()
            self.users = {row["username"]: row["id"] for row in db.execute("SELECT id,username FROM user")}
        self.store = DocumentStore(self.root)
        self.client = app.test_client()
        self.login("admin")

    def login(self, user):
        with self.client.session_transaction() as session:
            session["user_id"] = self.users[user]
            session["_csrf_token"] = self.csrf
            session["simpleoffice_language"] = "de"

    def document(self, name, data):
        return self.store.import_upload(io.BytesIO(data), name, "admin")

    def pdf(self, include_text=True):
        output = io.BytesIO()
        writer = canvas.Canvas(output)
        if include_text:
            writer.drawString(40, 700, "First unique page")
        else:
            writer.rect(40, 50, 60, 30)
        writer.showPage()
        if include_text:
            writer.drawString(40, 700, "Second unique page")
            writer.showPage()
        writer.save()
        return output.getvalue()

    def test_find_pdf_returns_the_actual_page_and_literal_excerpt(self):
        doc = self.document("Search.pdf", self.pdf())
        endpoint = f"/documents/reader/{doc['document_id']}/pdf/find"
        version = reader_version(doc)
        markup = self.client.get(f"/documents/reader/{doc['document_id']}")
        self.assertIn(b"data-reader-find", markup.data)
        self.assertIn(endpoint.encode(), markup.data)
        body = {"query": "SECOND   unique", "start_page": 1, "document_version": version}
        headers = {"X-CSRF-Token": self.csrf}
        self.assertEqual(403, self.client.post(endpoint, json=body).status_code)
        response = self.client.post(endpoint, json=body, headers=headers)
        self.assertEqual(200, response.status_code, response.data)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        result = response.get_json()
        self.assertEqual((1, 2, None), (result["first_page"], result["last_page"], result["next_page"]))
        self.assertTrue(result["has_text"])
        self.assertEqual([(2, "Second unique")], [(hit["page"], hit["match"]) for hit in result["hits"]])
        self.assertEqual([], self.client.post(endpoint, json={**body, "query": "Second.*"},
                                              headers=headers).get_json()["hits"])
        self.assertEqual(409, self.client.post(endpoint, json={**body, "document_version": "old"},
                                               headers=headers).status_code)
        self.login("limited")
        self.assertEqual(403, self.client.post(endpoint, json=body, headers=headers).status_code)

    def test_document_search_posts_current_pdf_phrase_and_keeps_saved_position(self):
        from bs4 import BeautifulSoup
        from reportlab.pdfgen.canvas import Canvas

        output = io.BytesIO()
        pdf = Canvas(output)
        for text in ("Cover with text", "An ordinary page", "Kranichmerkmal at the end"):
            pdf.drawString(50, 650, text)
            pdf.showPage()
        pdf.save()
        store = self.store
        book = store.import_upload(io.BytesIO(output.getvalue()), "Literal.pdf", "admin")
        book_id = book["document_id"]
        headers = {"X-CSRF-Token": self.csrf}
        # The document index can publish text asynchronously; bind this synthetic
        # fixture to the same original without relying on scan-worker timing.
        book = store.get_document(book_id)
        book["extracted_text"] = "Cover with text An ordinary page Kranichmerkmal at the end"
        book["text_extraction"] = {"source_sha256": book["sha256"], "status": "completed"}
        store._save_document(book)
        store._refresh_search_index(book)
        version = reader_version(book)
        ReadingStateStore(self.root).save_progress(book_id, "admin", {"page": 2}, 67, version)

        source = self.client.get("/documents/search", query_string={"q": "text:Kranichmerkmal"})
        self.assertEqual(200, source.status_code)
        self.assertEqual("no-referrer", source.headers["Referrer-Policy"])
        markup = BeautifulSoup(source.data, "html.parser")
        form = markup.select_one("[data-document-search-reader]").find_parent("form")
        endpoint = f"/documents/reader/{book_id}"
        self.assertEqual(endpoint, form["action"])
        self.assertEqual("post", form["method"])
        fields = {node["name"]: node["value"] for node in form.select("input")}
        self.assertEqual("Kranichmerkmal", fields["phrase"])
        self.assertEqual(version, fields["document_version"])
        self.assertIn(b"<mark>Kranichmerkmal</mark>", source.data)
        self.assertNotIn(b"data-document-search-reader", self.client.get(
            "/documents/search", query_string={"q": "text:Kranich*"}
        ).data)
        opened = self.client.post(endpoint, data=fields)
        self.assertEqual(200, opened.status_code)
        self.assertEqual("private, no-store", opened.headers["Cache-Control"])
        self.assertEqual("no-referrer", opened.headers["Referrer-Policy"])
        self.assertIn(b'data-document-search-entry="true"', opened.data)
        reader_root = BeautifulSoup(opened.data, "html.parser").select_one("#reader-root")
        notice = reader_root.select_one("[data-reader-inspection]")
        status = notice.select_one(":scope > [role=status]")
        self.assertEqual("polite", status["aria-live"])
        self.assertIn("Leseposition bleibt unverändert", status.get_text(strip=True))
        self.assertIsNone(status.select_one("a, button"))
        self.assertEqual(endpoint, notice.select_one(":scope > a")["href"])
        self.assertEqual("status", reader_root.select_one("[data-reader-find-status]")["role"])
        source_url = reader_root["data-pdf-url"]
        self.assertNotIn("Kranichmerkmal", source_url)
        file_response = self.client.get(source_url)
        self.assertEqual(200, file_response.status_code)
        self.assertEqual(output.getvalue(), file_response.data)
        self.assertEqual("private, no-store", file_response.headers["Cache-Control"])
        file_response.close()
        self.assertEqual(409, self.client.get(f"/documents/{book_id}/preview",
            query_string={"reader_version": "sha256:stale:v1"}).status_code)
        self.assertEqual("Kranichmerkmal", BeautifulSoup(
            opened.data, "html.parser").select_one("[data-reader-find-query]")["value"])
        self.assertEqual(403, self.client.post(endpoint, data={
            key: value for key, value in fields.items() if key != "_csrf_token"
        }).status_code)
        find_payload = {"query": fields["phrase"], "start_page": 1, "document_version": version}
        found = self.client.post(endpoint + "/pdf/find", json=find_payload, headers=headers)
        self.assertEqual(200, found.status_code)
        self.assertEqual([3], [hit["page"] for hit in found.get_json()["hits"]])
        self.assertIsNone(found.get_json()["next_page"])
        self.assertTrue(found.get_json()["all_pages_have_text"])
        state = ReadingStateStore(self.root).state(book_id, "admin")
        self.assertEqual({"page": 2}, state["locator"])

        changed = dict(fields, document_version="sha256:stale:v1")
        self.assertEqual(409, self.client.post(endpoint, data=changed).status_code)
        self.login("member")
        self.assertEqual(200, self.client.get(endpoint).status_code)
        self.store.update_metadata(book_id, author="admin", attributes={
            "chat_attachment": {"visibility": "chat", "allowed_local_users": ["admin"]},
        })
        self.assertEqual(404, self.client.post(endpoint, data=fields).status_code)
        self.assertEqual(404, self.client.post(endpoint + "/pdf/find", json=find_payload,
                                               headers=headers).status_code)
        self.assertEqual(404, self.client.get(source_url).status_code)
        self.login("limited")
        self.assertEqual(403, self.client.post(endpoint, data=fields).status_code)
        self.assertIn(self.client.get(source_url).status_code, {403, 404})
        self.assertEqual(403, self.client.post(endpoint + "/pdf/find", json=find_payload,
                                               headers=headers).status_code)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_READER_MARK_BROWSER") == "1", "Reader browser CI only")
    def test_document_search_to_reader_keyboard_unique_page_and_two_page_choice(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        documents = {}
        for label, marks in (("Einmalig", {3}), ("Mehrdeutig", {2, 33})):
            output = io.BytesIO()
            pdf = canvas.Canvas(output)
            terms = []
            for number in range(1, max(marks) + 2):
                text = label if number in marks else f"Ordinary text on page {number}"
                terms.append(text)
                pdf.drawString(40, 650, text)
                pdf.showPage()
            pdf.save()
            item = self.document(f"{label}.pdf", output.getvalue())
            book_id = item["document_id"]
            item = self.store.get_document(book_id)
            item["extracted_text"] = " ".join(terms)
            item["text_extraction"] = {"source_sha256": item["sha256"], "status": "completed"}
            self.store._save_document(item)
            self.store._refresh_search_index(item)
            ReadingStateStore(self.root).save_progress(book_id, "admin", {"page": 1}, 25, reader_version(item))
            documents[label] = book_id
        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    chromium = pw.chromium.launch()
                    for width, language in ((390, "de"), (1280, "en")):
                        with self.client.session_transaction() as state:
                            state["simpleoffice_language"] = language
                        cookie = self.client.get_cookie(cookie_name).value
                        for term, book_id in documents.items():
                            with self.subTest(width=width, term=term), chromium.new_context(
                                viewport={"width": width, "height": 850}
                            ) as context:
                                context.add_cookies([{"name": cookie_name, "value": cookie, "url": origin}])
                                page = context.new_page()
                                writes = []
                                page.on("request", lambda req: writes.append(req.url)
                                        if req.method == "POST" and req.url.endswith("/progress") else None)
                                page.goto(origin + f"/documents/search?q=text%3A{term}")
                                target = page.locator("[data-document-search-reader]")
                                expect(target).to_have_text("Im Reader suchen" if language == "de" else "Find in Reader")
                                expect(page.locator("[data-document-search-excerpt] mark")).to_have_text(term)
                                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                                target.focus()
                                target.press("Enter")
                                expect(page).to_have_url(origin + f"/documents/reader/{book_id}")
                                hits = page.locator("[data-reader-find-results] li")
                                page_field = page.locator("[data-reader-position]")
                                if term == "Einmalig":
                                    expect(hits).to_have_count(1)
                                    expect(page_field).to_have_value("3")
                                    expect(page.locator("[data-reader-find-preview] figcaption")).to_have_text(
                                        "Seite 3" if language == "de" else "Page 3")
                                else:
                                    expect(hits).to_have_count(2)
                                    expect(page_field).to_have_value("1")
                                    hits.nth(1).locator("button").first.press("Enter")
                                    expect(page_field).to_have_value("33")
                                self.assertFalse(writes)
                                page.go_back()
                                expect(page.locator("[data-document-search-excerpt] mark")).to_have_text(term)
                                self.assertEqual({"page": 1}, ReadingStateStore(self.root).state(
                                    book_id, "admin")["locator"])
                    chromium.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_reader_source_ranges_recheck_access_and_revision_after_staging(self):
        from app import documents_routes_content as routes

        for change, expected in (("rights", 404), ("version", 409)):
            with self.subTest(change=change):
                source = io.BytesIO()
                writer = canvas.Canvas(source)
                for page in (1, 2):
                    writer.drawString(40, 650, f"Range fixture {change} page {page}")
                    writer.showPage()
                writer.save()
                raw = source.getvalue()
                self.login("admin")
                item = self.document(f"range-{change}.pdf", raw)
                identifier = item["document_id"]
                version = reader_version(item)
                state_store = ReadingStateStore(self.root)
                state_store.save_progress(identifier, "member", {"page": 2}, 67, version)
                before = state_store.state(identifier, "member")
                self.login("member")
                url = f"/documents/{identifier}/preview"
                params = {"reader_version": version}
                headers = {"Range": "bytes=0-63"}
                with self.client.get(url, query_string=params, headers=headers) as valid:
                    self.assertEqual(206, valid.status_code)
                    self.assertEqual(raw[:64], valid.data)
                    self.assertEqual(f"bytes 0-63/{len(raw)}", valid.headers["Content-Range"])
                    self.assertEqual("private, no-store", valid.headers["Cache-Control"])
                output = io.BytesIO()
                pdf = canvas.Canvas(output)
                pdf.drawString(40, 650, "Replacement fixture")
                pdf.showPage()
                pdf.save()
                replacement = output.getvalue()
                stage = routes._verified_media_response
                closed = []
                staged = []

                def after_stage(document, *, as_attachment=False):
                    response = stage(document, as_attachment=as_attachment)
                    staged.append(response.status_code)
                    old_close = response.close

                    def close():
                        closed.append(True)
                        old_close()
                    response.close = close
                    if change == "rights":
                        self.store.update_metadata(identifier, author="admin", attributes={
                            "chat_attachment": {"visibility": "chat", "allowed_local_users": ["admin"]},
                        })
                    else:
                        self.store.replace_content(identifier, replacement, "admin", expected_sha256=item["sha256"])
                    return response

                with patch.object(routes, "_verified_media_response", side_effect=after_stage):
                    with self.client.get(url, query_string=params, headers=headers) as denied:
                        self.assertEqual(expected, denied.status_code)
                        self.assertNotIn(raw[:64], denied.data)
                        self.assertNotIn("Content-Range", denied.headers)
                        self.assertEqual([206], staged)
                        self.assertEqual([True], closed)
                after = state_store.state(identifier, "member")
                for key in ("saved_locator", "saved_version", "percent", "updated_at"):
                    self.assertEqual(before[key], after[key])
                self.assertEqual(change == "version", after["stale"])
                if change == "version":
                    self.assertEqual({}, after["locator"])
                    current = reader_version(self.store.get_document(identifier))
                    with self.client.get(url, query_string={"reader_version": current}, headers=headers) as valid:
                        self.assertEqual(206, valid.status_code)
                        self.assertEqual(replacement[:64], valid.data)
                else:
                    with self.client.get(url, query_string=params, headers=headers) as denied:
                        self.assertEqual(404, denied.status_code)
                    self.login("admin")
                    with self.client.get(url, query_string=params, headers=headers) as valid:
                        self.assertEqual(206, valid.status_code)
                        self.assertEqual(raw[:64], valid.data)

    def highlight_pdf(self, extra_pages=0):
        output = io.BytesIO()
        writer = canvas.Canvas(output, pagesize=(400, 600))
        for x, y in ((40, 550), (160, 220), *[(80, 450)] * extra_pages):
            writer.drawString(x, y, "Hafen Kran")
            writer.showPage()
        writer.save()
        return self.document("Synthetic-highlight.pdf", output.getvalue())

    @unittest.skipUnless(all(shutil.which(x) for x in ("pdfinfo", "pdftotext", "pdftoppm")), "Poppler required")
    def test_selected_pdf_page_highlight_only(self):
        doc = self.highlight_pdf()
        endpoint = f"/documents/reader/{doc['document_id']}/pdf/find"
        headers = {"X-CSRF-Token": self.csrf}
        body = {"query": "Hafen Kran", "start_page": 1, "document_version": reader_version(doc)}
        plain = self.client.post(endpoint, json=body, headers=headers).get_json()["hits"]
        self.assertEqual([1, 2], [hit["page"] for hit in plain])
        self.assertTrue(all("geometry" not in hit and "preview_png" not in hit for hit in plain))
        detail = {**body, "highlight_page": 2, "highlight_preview": True}
        response = self.client.post(endpoint, json=detail, headers=headers)
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        first, second = response.get_json()["hits"]
        self.assertNotIn("preview_png", first)
        with Image.open(io.BytesIO(base64.b64decode(second["preview_png"]))) as image:
            left, top, *_ = second["geometry"]["boxes"][0]
            box = ImageChops.invert(image.convert("L")).getbbox()
            self.assertAlmostEqual(left, box[0] / image.width, delta=.02)
            self.assertAlmostEqual(top, box[1] / image.height, delta=.03)
            self.assertGreater(top, .55)
        self.assertEqual(409, self.client.post(endpoint, json={**detail, "document_version": "old"},
                                               headers=headers).status_code)
        self.login("limited")
        self.assertEqual(403, self.client.post(endpoint, json=detail, headers=headers).status_code)

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_READER_MARK_BROWSER") == "1", "Reader browser CI only")
    def test_pdf_highlight_browser_tracks_selected_page_and_resizes(self):
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        doc = self.highlight_pdf(extra_pages=10)
        name = app.config.get("SESSION_COOKIE_NAME", "session")
        cookie = self.client.get_cookie(name).value
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            url = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as browser:
                    chromium = browser.chromium.launch()
                    context = chromium.new_context(viewport={"width": 1200, "height": 900})
                    context.add_cookies([{"name": name, "value": cookie, "url": url}])
                    page = context.new_page()
                    page.goto(f"{url}/documents/reader/{doc['document_id']}")
                    page.locator("[data-reader-find-query]").fill("Hafen Kran")
                    page.locator("[data-reader-find-start]").click()
                    results = page.locator("[data-reader-find-results] li")
                    expect(results).to_have_count(12)
                    preview = page.locator("[data-reader-find-preview]")
                    results.nth(1).locator("button").nth(1).click()
                    expect(preview.locator("figcaption")).to_have_text("Seite 2")
                    image = preview.locator("img")
                    box = preview.locator("[aria-hidden='true']").first
                    page.wait_for_function(
                        "document.querySelector('[data-reader-find-preview] img')?.naturalWidth > 0"
                    )
                    desktop_width = image.bounding_box()["width"]
                    page.set_viewport_size({"width": 390, "height": 850})
                    bounds = image.bounding_box()
                    self.assertLess(bounds["width"], desktop_width)
                    self.assertGreater((box.bounding_box()["y"] - bounds["y"]) / bounds["height"], .55)
                    first = results.first.locator("button").nth(1)
                    first.press("Enter")
                    title = results.first.locator("[data-reader-find-preview] figcaption")
                    expect(title).to_have_text("Seite 1")
                    expect(title).to_be_focused()
                    expect(title).to_be_in_viewport()
                    self.assertLess(float(box.evaluate("e => parseFloat(e.style.top)")), 15)
                    close = preview.get_by_role("button", name="Vorschau schließen")
                    expect(close).to_be_visible()
                    self.assertGreaterEqual(close.bounding_box()["height"], 44)
                    close.click()
                    expect(first).to_be_focused()
                    expect(preview).to_be_hidden()
                    first.press("Enter")
                    expect(title).to_be_focused()
                    title.press("Escape")
                    expect(first).to_be_focused()
                    expect(preview).to_be_hidden()
                    results.nth(1).locator("button").first.click()
                    expect(preview).to_be_hidden()
                    expect(page.locator("[data-reader-pdf-frame]")).to_have_attribute("src", re.compile(r"#page=2$"))
                    context.close()
                    chromium.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def test_find_pdf_keeps_blank_pages_and_continues_larger_documents(self):
        output = io.BytesIO()
        writer = canvas.Canvas(output)
        for page in range(1, 34):
            if page == 33:
                writer.drawString(40, 700, "Faraway literal phrase")
            writer.showPage()
        writer.save()
        doc = self.document("Pages.pdf", output.getvalue())
        endpoint = f"/documents/reader/{doc['document_id']}/pdf/find"
        headers = {"X-CSRF-Token": self.csrf}
        body = {"query": "Faraway literal", "start_page": 1, "document_version": reader_version(doc)}
        first = self.client.post(endpoint, json=body, headers=headers)
        self.assertEqual(200, first.status_code, first.data)
        self.assertFalse(first.get_json()["has_text"])
        self.assertEqual(33, first.get_json()["next_page"])
        second = self.client.post(endpoint, json={**body, "start_page": 33}, headers=headers)
        self.assertEqual(200, second.status_code, second.data)
        self.assertEqual([(33, "Faraway literal")], [(hit["page"], hit["match"]) for hit in second.get_json()["hits"]])
        self.assertIsNone(second.get_json()["next_page"])

    def test_android_find_keeps_page_boundaries_and_uses_one_descriptor_per_window(self):
        doc = self.document("Native.pdf", self.pdf())
        endpoint = f"/documents/reader/{doc['document_id']}/pdf/find"
        headers = {"X-CSRF-Token": self.csrf}
        body = {"query": "needle", "start_page": 1, "document_version": reader_version(doc)}
        seen = []

        def extract(fd, first):
            self.assertEqual(os.read(fd, 5), b"%PDF-")
            seen.append((fd, first))
            pages = ["", "Needle on two"] + [""] * 30 if first == 1 else ["Needle on thirty-three"]
            return ("ok", first, 33, pages)

        with patch.object(sys, "getandroidapilevel", return_value=24, create=True), patch.object(
            android_pdf_ocr, "_window_extractor", extract
        ), patch("app.reader_routes.pdf_find_window", side_effect=AssertionError("desktop extractor used")):
            first = self.client.post(endpoint, json=body, headers=headers)
            self.assertEqual(200, first.status_code, first.data)
            self.assertEqual([2], [hit["page"] for hit in first.get_json()["hits"]])
            self.assertEqual(33, first.get_json()["next_page"])
            self.assertEqual("private, no-store", first.headers["Cache-Control"])
            second = self.client.post(endpoint, json={**body, "start_page": 33}, headers=headers)
            self.assertEqual(200, second.status_code, second.data)
            self.assertEqual([33], [hit["page"] for hit in second.get_json()["hits"]])
            self.assertIsNone(second.get_json()["next_page"])
            wrong_version = self.client.post(endpoint, json={**body, "document_version": "old"}, headers=headers)
            self.assertEqual(409, wrong_version.status_code)
            self.login("limited")
            self.assertEqual(403, self.client.post(endpoint, json=body, headers=headers).status_code)
        self.assertEqual([1, 33], [first for _, first in seen])
        for fd, _ in seen:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_android_find_fails_closed_for_old_platform_and_incomplete_window(self):
        doc = self.document("Native-limit.pdf", self.pdf())
        endpoint = f"/documents/reader/{doc['document_id']}/pdf/find"
        headers = {"X-CSRF-Token": self.csrf}
        body = {"query": "needle", "start_page": 1, "document_version": reader_version(doc)}
        with patch.object(sys, "getandroidapilevel", return_value=34, create=True), patch.object(
            android_pdf_ocr, "_window_extractor", None
        ):
            self.assertEqual(503, self.client.post(endpoint, json=body, headers=headers).status_code)
        with patch.object(sys, "getandroidapilevel", return_value=24, create=True):
            for result, status in (
                (("ok", 1, 2, ["needle"]), 422),
                (("too_much_text", 1, 0, []), 413),
                (("invalid_page", 1, 0, []), 404),
                (("busy", 0, 0, []), 503),
            ):
                with self.subTest(result=result), patch.object(
                    android_pdf_ocr, "_window_extractor", return_value=result
                ):
                    response = self.client.post(endpoint, json=body, headers=headers)
                    self.assertEqual(status, response.status_code, response.data)
                    self.assertNotIn("hits", response.get_json())

"""End-to-end HTTP regressions for literal search in the PDF Reader."""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reportlab.pdfgen import canvas

from app import android_pdf_ocr, app
from app import db as database
from app.document_store import DocumentStore
from app.reading_store import reader_version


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

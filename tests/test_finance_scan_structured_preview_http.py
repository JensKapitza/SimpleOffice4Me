"""Private, read-only rendering of detected bank-statement cells and balances."""
from io import BytesIO
from pathlib import Path
import shutil
import unittest

from bs4 import BeautifulSoup
from reportlab.pdfgen import canvas

from app import app, db
from app.document_store import DocumentStore
from app.finance_scan_profiles import FolderScanProfiles
from tests.http_api_fixture import PublicHttpTestCase


def _statement():
    payload = BytesIO()
    writer = canvas.Canvas(payload, pagesize=(400, 600))
    for page in (1, 2):
        writer.drawString(280, 550, f"Seite {page} / 2")
        writer.drawString(35, 505, "Alter Saldo 1.234,56 EUR")
        writer.drawString(35, 380, "05.11.2026")
        writer.drawString(115, 380, "Blaue Kiste")
        writer.drawString(275, 380, "-5,00")
        writer.drawString(35, 45, "Endsaldo 1.229,56 EUR")
        if page == 2:
            writer.drawString(35, 25, "Neuer Saldo 1.239,56 EUR")
        writer.showPage()
    writer.save()
    return payload.getvalue()


@unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local Poppler required")
class StructuredPreviewHttpTests(PublicHttpTestCase):
    def test_persisted_pdf_provenance_and_ambiguous_closing_balance(self):
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("owner",)).fetchone()[0]
        scope = f"user:{actor_id}"
        root = Path(app.config["DOCUMENT_ROOT"])
        profiles = FolderScanProfiles(root)
        folder = profiles.create_target(scope, "Fiktiver Auszug")
        profile = profiles.save(scope, folder.folder_id, folder.folder_id, {
            "version": 2, "statement": {
                "booking_band": [.30, .60],
                "columns": {"date": [.05, .24], "purpose": [.25, .65], "amount": [.67, .91]},
                "folio": [.68, .05, .96, .14],
                "opening": [.04, .13, .57, .22],
                "closing": [.04, .87, .57, .99],
            },
        }, expected_version=0)
        selector = f"{folder.folder_id}:{profile.version}:{profile.digest}"
        store = DocumentStore(root)
        doc = store.import_upload(BytesIO(_statement()), "Fiktiver Auszug.pdf", "owner")
        url = f"/documents/business/bookkeeping/finances/statements/scan-sample/from-document/{doc['document_id']}"
        for page, language in ((1, "de"), (2, "en")):
            with self.subTest(page=page):
                with self.client.session_transaction() as session:
                    session["simpleoffice_language"] = language
                headers = self._csrf_headers(self.client, url)
                response = self.client.post(url, data={
                    "page": str(page), "source_sha256": doc["sha256"],
                    "_csrf_token": headers["X-CSRF-Token"], "archive_profile": selector,
                }, headers=headers)
                self.assertEqual(200, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                markup = BeautifulSoup(response.data, "html.parser")
                self.assertEqual(selector, markup.select_one("#scan-archive-profile option[selected]")["value"])
                preview = markup.select_one("[data-archive-structured]")
                text = " ".join(preview.get_text(" ", strip=True).split())
                self.assertIn(f"{page} / 2", text)
                self.assertIn(("1234,56" if language == "de" else "1234.56"), text)
                self.assertIn("EUR", text)
                self.assertIn("Blaue Kiste", text)
                self.assertEqual(1, len(preview.select("tbody tr")))
                self.assertEqual("-5,00" if language == "de" else "-5.00",
                                 preview.select_one("tbody tr").select("td")[3].get_text(strip=True))
                if language == "de":
                    self.assertIn("Nur Vorschau", text)
                    self.assertIn("1229,56", text)
                    self.assertIn("PDF-Text · Seite 1, Zeile", text)
                else:
                    self.assertIn("Review only", text)
                    self.assertIn("No single balance could be read", text)
                    self.assertNotIn("1229.56", text)
                    self.assertNotIn("1239.56", text)
        self.assertEqual(profile, profiles.read(scope, folder.folder_id, folder.folder_id))
        self.assertEqual(doc["sha256"], store.get_document(doc["document_id"])["sha256"])

    def test_archived_preview_rechecks_current_session_on_every_response(self):
        from unittest.mock import patch

        from app.finance_scan_archived_web import render_archived_statement_sample
        from app.private_read_aloud import ReadAloudError

        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username='owner'").fetchone()[0]
        root = Path(app.config["DOCUMENT_ROOT"])
        store = DocumentStore(root)
        doc = store.import_upload(BytesIO(_statement()), "Private Testdatei.pdf", "owner")
        profiles = FolderScanProfiles(root)
        scope = f"user:{actor_id}"
        folder = profiles.create_target(scope, "Privates Testmuster")
        profiles.save(scope, folder.folder_id, folder.folder_id, {
            "version": 2, "statement": {
                "booking_band": [.30, .60],
                "columns": {"date": [.05, .24], "purpose": [.25, .65], "amount": [.67, .91]},
                "folio": [.68, .05, .96, .14],
            },
        }, expected_version=0)
        url = f"/documents/business/bookkeeping/finances/statements/scan-sample/from-document/{doc['document_id']}"

        def renew(language):
            with app.app_context():
                version = db.get_db().execute("SELECT auth_version FROM user WHERE id=?", (actor_id,)).fetchone()[0]
            with self.client.session_transaction() as state:
                state["user_id"] = actor_id
                state["auth_version"] = version
                state["simpleoffice_language"] = language

        def revoke():
            db.get_db().execute("UPDATE user SET auth_version=auth_version+1 WHERE id=?", (actor_id,))
            db.get_db().commit()

        def denied(response, language):
            self.assertEqual(403, response.status_code)
            self.assertEqual("no-store", response.headers["Cache-Control"])
            self.assertNotIn(b"Private Testdatei", response.data)
            self.assertNotIn(b"Privates Testmuster", response.data)
            self.assertNotIn(doc["sha256"].encode("ascii"), response.data)
            self.assertNotIn(b"data:image/png", response.data)
            self.assertIn(b"Access denied." if language == "en" else b"Zugriff verweigert.", response.data)

        for failure, language in ((False, "de"), (True, "en")):
            with self.subTest(failure=failure, language=language):
                renew(language)
                headers = self._csrf_headers(self.client, url)

                def during_preview(*args, **kwargs):
                    revoke()
                    if failure:
                        raise ReadAloudError("unreadable", 422)
                    return render_archived_statement_sample(*args, **kwargs)

                with patch("app.finance_scan_archived_web.render_archived_statement_sample", side_effect=during_preview):
                    response = self.client.post(url, data={
                        "page": "1", "source_sha256": doc["sha256"],
                        "_csrf_token": headers["X-CSRF-Token"],
                    }, headers=headers)
                denied(response, language)

        renew("de")
        original_read = FolderScanProfiles.read

        def revoke_while_listing(*args, **kwargs):
            result = original_read(*args, **kwargs)
            revoke()
            return result

        with patch.object(FolderScanProfiles, "read", revoke_while_listing):
            response = self.client.get(url)
        denied(response, "de")
        self.assertEqual(doc["sha256"], store.get_document(doc["document_id"])["sha256"])

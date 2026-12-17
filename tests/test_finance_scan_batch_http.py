"""Private batch preview exercised through the real finance route."""
from io import BytesIO
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from reportlab.pdfgen import canvas

from app import app, db
from app.document_store import DocumentStore
from app.finance_scan_profiles import FolderScanProfiles
from app.finance_store import FinanceStore
from tests.http_api_fixture import PublicHttpTestCase

URL = "/documents/business/bookkeeping/finances/statements/scan-batch"


def pdf(number, *, total=2):
    payload = BytesIO()
    writer = canvas.Canvas(payload, pagesize=(400, 600))
    writer.drawString(280, 550, f"Seite {number} / {total}")
    writer.drawString(35, 505, "Alter Saldo 1.234,56 EUR")
    writer.drawString(35, 380, f"0{number}.11.2026")
    writer.drawString(115, 380, f"Fiktive Buchung {number}")
    writer.drawString(275, 380, "-5,00")
    writer.showPage()
    writer.save()
    return BytesIO(payload.getvalue())


@unittest.skipUnless(shutil.which("pdftotext"), "local Poppler required")
class BatchPreviewHttpTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        with app.app_context():
            actor_id = db.get_db().execute("SELECT id FROM user WHERE username=?", ("owner",)).fetchone()[0]
        self.root = Path(app.config["DOCUMENT_ROOT"])
        self.profiles = FolderScanProfiles(self.root)
        self.owner = f"user:{actor_id}"
        self.folder = self.profiles.create_target(self.owner, "Fiktiver Auszug")
        self.profile = self.profiles.save(self.owner, self.folder.folder_id, self.folder.folder_id, {
            "version": 2, "statement": {
                "booking_band": [.30, .60],
                "columns": {"date": [.05, .24], "purpose": [.25, .65], "amount": [.67, .91]},
                "folio": [.68, .05, .96, .14],
            },
        }, expected_version=0)
        self.finance = FinanceStore(self.root)
        self.account = self.finance.create_account({"name": "Fiktives Konto", "currency": "EUR"}, "owner")
        store = DocumentStore(self.root)
        self.first = store.import_upload(pdf(1), "Demo-erste.pdf", "owner")
        self.second = store.import_upload(pdf(2), "Demo-zweite.pdf", "owner")
        with self.client.session_transaction() as session:
            session["simpleoffice_language"] = "de"
        csrf = self._csrf_headers(self.client, URL)["X-CSRF-Token"]
        self.fields = {
            "_csrf_token": csrf, "account_id": self.account["account_id"], "confirmed": "1",
            "statement": "SYN-01", "month": "2026-11",
            "profile": f"{self.folder.folder_id}:{self.profile.version}:{self.profile.digest}",
            "source_0": self.token(self.second), "page_0": "1",
            "source_1": self.token(self.first), "page_1": "1",
        }

    @staticmethod
    def token(doc):
        return f"{doc['document_id']}:{doc['sha256']}"

    def test_two_files_from_reversed_selection_keep_provenance_without_booking(self):
        response = self.client.post(URL, data=self.fields)
        self.assertEqual(200, response.status_code, response.get_data(as_text=True)[-900:])
        self.assertIn("no-store", response.headers["Cache-Control"])
        text = response.get_data(as_text=True)
        self.assertIn("Alle gedruckten Seiten sind in dieser Auswahl.", text)
        self.assertLess(text.index(">Demo-erste.pdf</a>"), text.index(">Demo-zweite.pdf</a>"))
        self.assertIn("Fiktive Buchung 1", text)
        self.assertIn("Fiktive Buchung 2", text)
        self.assertIn("PDF-Text", text)
        self.assertEqual([], self.finance.bank_transactions(self.account["account_id"], "owner"))

    def test_invalid_fifth_or_stale_second_reference_never_extracts_first(self):
        with patch("app.finance_scan_batch_web.preview_archived_batch") as extract:
            invalid = self.fields | {"source_4": self.token(self.first), "page_4": "1"}
            self.assertEqual(400, self.client.post(URL, data=invalid).status_code)
            stale = self.fields | {"source_1": f"{self.first['document_id']}:{'a' * 64}"}
            self.assertEqual(409, self.client.post(URL, data=stale).status_code)
            extract.assert_not_called()

    def test_oversized_form_is_refused_before_csrf_or_extraction(self):
        with patch("app.finance_scan_batch_web.preview_archived_batch") as extract:
            response = self.client.post(URL, data="value=" + ("a" * 8192),
                                        content_type="application/x-www-form-urlencoded")
        self.assertEqual(413, response.status_code)
        extract.assert_not_called()

    def test_stale_template_after_extraction_discards_renderable_rows(self):
        from app.finance_scan_batch_web import preview_archived_batch
        def extract_and_change(*args, **kwargs):
            result = preview_archived_batch(*args, **kwargs)
            layout = {**self.profile.layout, "statement": {
                **self.profile.layout["statement"], "folio": [.67, .05, .96, .14],
            }}
            self.profiles.save(self.owner, self.folder.folder_id, self.folder.folder_id, layout,
                               expected_version=self.profile.version)
            return result
        with patch("app.finance_scan_batch_web.preview_archived_batch", side_effect=extract_and_change):
            response = self.client.post(URL, data=self.fields)
        self.assertEqual(409, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotIn(b"Fiktive Buchung", response.data)

    def test_another_accounts_owner_cannot_use_the_preview(self):
        other = self.finance.create_account({"name": "Kein eigenes Konto"}, "another-user")
        with patch("app.finance_scan_batch_web.preview_archived_batch") as extract:
            response = self.client.post(URL, data=self.fields | {"account_id": other["account_id"]})
            self.assertEqual(404, response.status_code)
            self.assertNotIn(b"Kein eigenes Konto", response.data)
            extract.assert_not_called()

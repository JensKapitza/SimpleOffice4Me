"""Private batch preview exercised through the real finance route."""
from io import BytesIO
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from reportlab.pdfgen import canvas

from app import app, db
from app.document_store import DocumentStore
from app.finance_scan_profiles import FolderScanProfiles
from app.finance_store import FinanceStore
from app.virtual_filesystem import VirtualFileSystem
from tests.http_api_fixture import PublicHttpTestCase

URL = "/documents/business/bookkeeping/finances/statements/scan-batch"


def pdf(number, *, total=2, physical_page=1):
    payload = BytesIO()
    writer = canvas.Canvas(payload, pagesize=(400, 600))
    for _ in range(physical_page - 1):
        writer.showPage()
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

    def test_row_evidence_distinguishes_pdf_page_from_printed_folio(self):
        later = DocumentStore(self.root).import_upload(
            pdf(2, physical_page=3), "Demo-mehrseitig.pdf", "owner",
        )
        fields = self.fields | {"source_0": self.token(later), "page_0": "3"}
        for language, page_label, method in (
            ("de", "PDF-Seite", "PDF-Text · Zeile"),
            ("en", "PDF page", "PDF text · line"),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.post(URL, data=fields)
                self.assertEqual(200, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                result = BeautifulSoup(response.data, "html.parser").select_one(
                    'section[aria-labelledby="batch-review-title"]',
                )
                tables = result.select("article table")
                self.assertEqual(2, len(tables))
                for table, filename, physical_page in zip(
                    tables, ("Demo-erste.pdf", "Demo-mehrseitig.pdf"), (1, 3), strict=True,
                ):
                    caption = table.select_one("caption .visually-hidden")
                    self.assertIsNotNone(caption, "table name lacks the originating document and PDF page")
                    self.assertEqual(f"· {filename} · {page_label} {physical_page}", caption.get_text(" ", strip=True))
                    source_cells = table.select("tbody tr > td:last-child")
                    self.assertEqual(1, len(source_cells))
                    source = " ".join(source_cells[0].get_text(" ", strip=True).split())
                    self.assertRegex(source, rf"^{page_label} {physical_page} · {method} [0-9]+$")
                self.assertIn("2/2", result.select("article")[1].get_text(" ", strip=True))
                self.assertEqual([], self.finance.bank_transactions(self.account["account_id"], "owner"))

    def test_complete_page_numbers_do_not_claim_that_statement_identity_was_verified(self):
        for language, explanation in (
            ("de", "Sie wurden nicht mit den PDFs abgeglichen."),
            ("en", "They were not verified against the PDFs."),
        ):
            with self.subTest(language=language):
                with self.client.session_transaction() as state:
                    state["simpleoffice_language"] = language
                response = self.client.post(URL, data=self.fields)
                self.assertEqual(200, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
                page = BeautifulSoup(response.data, "html.parser")
                result = page.select_one('section[aria-labelledby="batch-review-title"]')
                self.assertEqual("batch-identity-note", result["aria-describedby"])
                self.assertIn(explanation, result.select_one("#batch-identity-note").get_text(" ", strip=True))
                amount = "-5.00" if language == "en" else "-5,00"
                self.assertEqual([amount, amount],
                                 [cell.get_text(strip=True) for cell in result.select("tbody tr > td:nth-of-type(3)")])
                status = ("All printed pages are in this selection." if language == "en"
                          else "Alle gedruckten Seiten sind in dieser Auswahl.")
                self.assertIn(status, result.select_one('[role="status"]').get_text(" ", strip=True))
                self.assertEqual([], self.finance.bank_transactions(self.account["account_id"], "owner"))

    def test_older_pdf_can_be_selected_from_the_document_without_extraction_on_get(self):
        older = self.first
        recent_non_pdfs = [
            {"document_id": f"synthetic-{index}", "last_path": f"inbox/recent-{index}.txt"}
            for index in range(80)
        ]
        document_page = {"documents": recent_non_pdfs, "has_next": True}
        detail = self.client.get(f"/documents/{older['document_id']}")
        self.assertEqual(200, detail.status_code)
        self.assertIn(f"{URL}?document={older['document_id']}", detail.get_data(as_text=True))
        with (
            patch("app.finance_scan_batch_web.DocumentStore.document_page", return_value=document_page),
            patch("app.finance_scan_batch_web.preview_archived_batch") as extract,
        ):
            empty = self.client.get(URL)
            intro = BeautifulSoup(empty.data, "html.parser").select_one("#batch-source-intro")
            self.assertIsNotNone(intro)
            message = intro.get_text(" ", strip=True)
            self.assertIn("Suche hier nach Dateiname oder Ordner, auch für ältere Auszüge.", message)
            self.assertIn("PDF-Seiten gemeinsam prüfen", message)
            self.assertNotIn(self.token(older).encode(), empty.data)
            opened = self.client.get(URL, query_string={"document": older["document_id"]})
            self.assertEqual(200, opened.status_code)
            self.assertIn("no-store", opened.headers["Cache-Control"])
            text = opened.get_data(as_text=True)
            self.assertIn(f'<option value="{self.token(older)}" selected>', text)
            self.assertIn(f'<form method="post" action="{URL}"', text)
            extract.assert_not_called()
        with patch("app.finance_scan_batch_web.DocumentStore.document_page", return_value=document_page):
            result = self.client.post(URL, data=self.fields | {"source_0": self.token(older), "source_1": ""})
        self.assertEqual(200, result.status_code)
        self.assertIn(f'<option value="{self.token(older)}" selected>', result.get_data(as_text=True))

    def test_same_basename_is_distinguished_by_visible_folder(self):
        store = DocumentStore(self.root)
        one = store.import_upload(pdf(1), "Gleicher-Name.pdf", "owner")
        one = store.move_document(one["document_id"], "Demo-Nord", "owner")
        two = store.import_upload(pdf(2), "Gleicher-Name.pdf", "owner")
        two = store.move_document(two["document_id"], "Demo-Sued", "owner")
        self.assertNotEqual(one["last_path"], two["last_path"])
        response = self.client.get(URL)
        self.assertEqual(200, response.status_code)
        text = response.get_data(as_text=True)
        for doc in (one, two):
            self.assertIn(f'>{doc["last_path"]}</option>', text)

    def test_find_two_older_pdfs_preserves_selection_and_does_not_read_them(self):
        store = DocumentStore(self.root)
        one = store.import_upload(pdf(1), "Alt-Auszug.pdf", "owner")
        one = store.move_document(one["document_id"], "Demo-Nord", "owner")
        two = store.import_upload(pdf(2), "Alt-Auszug.pdf", "owner")
        two = store.move_document(two["document_id"], "Demo-Sued", "owner")
        blocked = store.import_upload(pdf(3), "Alt-Auszug-intern.pdf", "owner")
        not_pdf = store.import_upload(BytesIO(b"no PDF"), "Alt-Auszug.txt", "owner")
        selection = self.fields | {"source_0": self.token(one), "source_1": ""}
        original_allows = VirtualFileSystem.allows

        def allows(vfs, actor, path, operation):
            return False if path == blocked["last_path"] else original_allows(vfs, actor, path, operation)

        with (
            patch("app.finance_scan_batch_web.DocumentStore.document_page",
                  return_value={"documents": [], "has_next": True}),
            patch("app.finance_scan_batch_web.VirtualFileSystem.allows", autospec=True, side_effect=allows),
            patch("app.finance_scan_batch_web.preview_archived_batch") as extract,
        ):
            initial = self.client.get(URL)
            self.assertNotIn(self.token(one).encode(), initial.data)
            found = self.client.post(URL, data=selection | {"source_query": "Demo-Sued", "source_action": "find"})
            self.assertEqual(200, found.status_code)
            self.assertIn("no-store", found.headers["Cache-Control"])
            page = BeautifulSoup(found.data, "html.parser")
            self.assertEqual(self.token(one), page.select_one("#batch-src-0 option[selected]")["value"])
            self.assertEqual(two["last_path"], page.select_one(f'#batch-src-1 option[value="{self.token(two)}"]').text)
            self.assertEqual("SYN-01", page.select_one("#batch-number")["value"])
            self.assertEqual(self.fields["profile"], page.select_one("#batch-profile option[selected]")["value"])
            all_found = self.client.post(URL, data=selection | {"source_query": "Alt-Auszug", "source_action": "find"})
            self.assertNotIn(blocked["last_path"].encode(), all_found.data)
            self.assertNotIn(not_pdf["last_path"].encode(), all_found.data)
            no_match = self.client.post(URL, data=selection | {"source_query": "does-not-exist", "source_action": "find"})
            self.assertIn("Keine passenden gespeicherten PDFs.", no_match.get_data(as_text=True))
            self.assertIn(f'<option value="{self.token(one)}" selected>', no_match.get_data(as_text=True))
            extract.assert_not_called()
        result = self.client.post(URL, data=self.fields | {"source_0": self.token(one), "source_1": self.token(two)})
        self.assertEqual(200, result.status_code)
        self.assertIn(f'>{one["last_path"]}</a>', result.get_data(as_text=True))
        self.assertIn(f'>{two["last_path"]}</a>', result.get_data(as_text=True))
        self.assertEqual([], self.finance.bank_transactions(self.account["account_id"], "owner"))

    def test_unavailable_document_is_not_preselected_or_extracted(self):
        with patch("app.finance_scan_batch_web.preview_archived_batch") as extract:
            response = self.client.get(URL, query_string={"document": "not-an-existing-document"})
            self.assertEqual(404, response.status_code)
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertIn("Ein ausgewähltes Konto oder Dokument ist nicht verfügbar.", response.get_data(as_text=True))
            self.assertNotIn(b'<option value="not-an-existing-document', response.data)
            extract.assert_not_called()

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

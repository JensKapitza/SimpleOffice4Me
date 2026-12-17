from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from reportlab.pdfgen import canvas

from app.document_store import DocumentStore
from app.finance_scan_archived_source import ScanSource
from app.finance_scan_batch_archived import AuthorizedScanPage, preview_archived_batch
from app.private_read_aloud import ReadAloudError
from app.v2.storage_runtime import storage_for


@unittest.skipUnless(shutil.which("pdftotext"), "Poppler is needed for saved PDF fixtures")
class ArchivedBatchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.context = dict(columns={"date": (.03, .17), "purpose": (.2, .70), "amount": (.70, .91)},
                            booking_band=(.25, .65), folio_region=(.05, .01, .5, .15), language="de")

    def saved(self, num, total, *, opening=None, closing=None, extra_folio=None):
        stream = BytesIO()
        pdf = canvas.Canvas(stream, pagesize=(600, 800))
        pdf.drawString(40, 750, f"Seite {num} / {total}")
        if extra_folio:
            pdf.drawString(40, 735, extra_folio)
        if opening:
            pdf.drawString(40, 716, opening)
        if closing:
            pdf.drawString(40, 160, closing)
        pdf.drawString(30, 550, f"0{num}.11.2026")
        pdf.drawString(185, 550, "Synthetic booking")
        pdf.drawString(480, 550, "+125,00")
        pdf.drawString(185, 534, "Synthetic continuation")
        # A second page-like marker outside the configured region is not the folio.
        pdf.drawString(40, 70, "Seite 4 / 7")
        pdf.save()
        data = stream.getvalue()
        doc = DocumentStore(self.root).import_upload(BytesIO(data), f"test-{num}.pdf", "scanner")
        src = ScanSource(doc["document_id"], sha256(data).hexdigest(), 1)
        return AuthorizedScanPage(doc, src, ("test-account", "SYN-01", "2026-11", "EUR"))

    def preview(self, *pages, **opts):
        return preview_archived_batch(storage_for(self.root, "scanner"), pages, **(self.context | opts))

    def test_reverse_archived_pages_keep_origin_and_unconfirmed_salden(self):
        second, first = self.saved(2, 2), self.saved(1, 2)
        result = self.preview(second, first)
        self.assertEqual(result.scan.page_status, "complete")
        self.assertEqual(result.scan.balance_status, "unchecked")
        self.assertEqual([x.source for x in result.pages], [first.source, second.source])
        self.assertEqual(len(result.pages[0].rows[0].evidence), 2)
        self.assertEqual(result.pages[0].rows[0].amount_cents, 12500)

    def test_shows_missing_pages_only_from_selected_region_and_confirmed_identity(self):
        page = self.saved(1, 3)
        self.assertEqual(self.preview(page).scan.missing_pages, (2, 3))
        self.assertEqual(self.preview(replace(page, statement_key=None)).scan.page_status, "unconfirmed_statement")
        self.assertEqual(self.preview(page, folio_region=(.7, .01, .9, .15)).scan.page_status, "unknown")

    def test_conflicting_page_numbers_keep_rows_without_claiming_completeness(self):
        conflict, first = self.saved(2, 2, extra_folio="Seite 1 / 2"), self.saved(1, 2)
        result = self.preview(conflict, first)
        self.assertEqual("conflicting_folios", result.scan.page_status)
        self.assertEqual((), result.scan.missing_pages)
        self.assertEqual("unchecked", result.scan.balance_status)
        self.assertTrue(result.pages[0].folio_conflict)
        self.assertEqual(conflict.source, result.pages[0].source)
        self.assertEqual(12500, result.pages[0].rows[0].amount_cents)

    def test_invalid_second_reference_or_geometry_fails_before_extracting_first_document(self):
        first, second = self.saved(1, 2), self.saved(2, 2)
        stale = replace(second, source=replace(second.source, revision_sha256="a" * 64))
        with patch("app.finance_scan_batch_archived.read_archived_statement_layout") as extract:
            with self.assertRaises(ReadAloudError) as err:
                self.preview(first, stale)
            self.assertEqual(err.exception.code, "document_changed")
            with self.assertRaisesRegex(ValueError, "overlaps"):
                self.preview(first, second, folio_region=(.1, .2, .5, .4))
            extract.assert_not_called()

    def test_selected_salden_remain_suggestions_until_rows_are_confirmed(self):
        page = self.saved(1, 1, opening="Anfangssaldo -25,00 EUR", closing="Endsaldo 100,00 EUR")
        opts = dict(opening_region=(.05, .08, .5, .15), closing_region=(.05, .76, .5, .85))
        result = self.preview(page, **opts)
        self.assertEqual(-2500, result.pages[0].scan.opening_cents)
        self.assertEqual(10000, result.pages[0].scan.closing_cents)
        opening, closing = result.pages[0].balances
        self.assertEqual((page.source, "opening", -2500, "pdf_text"), (
            opening.source, opening.kind, opening.cents, opening.source_kind,
        ))
        self.assertEqual("Anfangssaldo -25,00 EUR", opening.raw_text)
        self.assertEqual("Endsaldo 100,00 EUR", closing.raw_text)
        self.assertGreater(closing.row_number, opening.row_number)
        self.assertEqual("unchecked", result.scan.balance_status)
        self.assertEqual("unchecked", self.preview(page).scan.balance_status)

    def test_wrong_currency_from_configured_region_is_not_a_balance(self):
        page = self.saved(1, 1, closing="Endsaldo 100,00 USD")
        result = self.preview(page, closing_region=(.05, .76, .5, .85))
        self.assertIsNone(result.pages[0].scan.closing_cents)
        self.assertEqual((), result.pages[0].balances)

    def test_partial_or_malformed_identity_is_rejected_before_loading_any_source(self):
        first, second = self.saved(1, 2), self.saved(2, 2)
        for key in ((), ("test-account", "SYN-01", "2026-11"),
                    ("test-account", "SYN-01", "", "EUR"),
                    ("test-account", "SYN-01", "2026-11", "eur"),
                    ("test-account", "SYN-01", "2026-11", 978)):
            with self.subTest(key=key), patch("app.finance_scan_batch_archived.read_archived_statement_layout") as extract:
                with self.assertRaisesRegex(ValueError, "confirmed statement identity"):
                    self.preview(first, replace(second, statement_key=key))
                extract.assert_not_called()

    def test_same_account_different_statement_period_or_currency_stays_separate(self):
        first, second = self.saved(1, 2), self.saved(2, 2)
        for key in (("test-account", "SYN-02", "2026-11", "EUR"),
                    ("test-account", "SYN-01", "2026-12", "EUR"),
                    ("test-account", "SYN-01", "2026-11", "USD")):
            with self.subTest(key=key):
                result = self.preview(first, replace(second, statement_key=key))
                self.assertEqual("mixed_statements", result.scan.page_status)
                self.assertEqual("unchecked", result.scan.balance_status)
                self.assertEqual([first.source, second.source], [page.source for page in result.pages])

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from app.finance_scan_batch_preview import BatchPage, ScanSource, inspect_scan_batch
from app.finance_scan_layout import parse_word_layout
from app.finance_scan_rows import parse_statement_rows
from app.finance_statement_scan import Folio, ScanPage

PROFILE = {"date": (.03, .17), "purpose": (.2, .70), "amount": (.70, .91)}
KEY = ("test-account", "SYN-01", "2026-11", "EUR")


@unittest.skipUnless(shutil.which("pdftotext"), "Poppler is needed for the real PDF fixture")
class BatchPreviewTests(unittest.TestCase):
    def make_page(self, folder, index, total, amount, *, checked=False, key=KEY):
        from reportlab.pdfgen import canvas

        path = Path(folder) / f"synthetic-{index}.pdf"
        pdf = canvas.Canvas(str(path), pagesize=(600, 800))
        pdf.drawString(40, 750, f"Seite {index} / {total}")
        pdf.drawString(30, 550, f"0{index}.11.2026")
        pdf.drawString(185, 550, "Synthetic booking")
        pdf.drawString(480, 550, amount)
        pdf.drawString(185, 534, "Synthetic continuation")
        pdf.save()
        data = path.read_bytes()
        tsv = subprocess.run(
            ["pdftotext", "-f", "1", "-l", "1", "-enc", "UTF-8", "-tsv", str(path), "-"],
            check=True, capture_output=True, timeout=6,
        ).stdout
        layout = parse_word_layout(tsv, source="pdf_text")[1]
        rows = parse_statement_rows(layout, PROFILE, top=.25, bottom=.65)
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0].evidence), 2)
        return BatchPage(
            ScanSource(f"doc-{index}", sha256(data).hexdigest(), 1),
            ScanPage(key, Folio(index, total), (-999,), 100_000 if index == 1 else None,
                     111_000 if index == total else None),
            rows, checked,
        )

    def test_reverse_two_distinct_real_pdf_pages_and_keep_source_and_row_coordinates(self):
        with TemporaryDirectory() as folder:
            page2 = self.make_page(folder, 2, 2, "-15,00", checked=True)
            page1 = self.make_page(folder, 1, 2, "+125,00", checked=True)
        result = inspect_scan_batch([page2, page1])
        self.assertEqual(result.scan.page_status, "complete")
        self.assertEqual(result.scan.balance_status, "balanced")
        self.assertEqual([p.source.document_id for p in result.pages], ["doc-1", "doc-2"])
        self.assertEqual([p.source.physical_page for p in result.pages], [1, 1])
        self.assertNotEqual(page1.source.revision_sha256, page2.source.revision_sha256)
        self.assertEqual(result.pages[0].rows[0].evidence, page1.rows[0].evidence)

    def test_only_first_pdf_lists_missing_printed_pages(self):
        with TemporaryDirectory() as folder:
            page = self.make_page(folder, 1, 3, "+125,00")
        result = inspect_scan_batch([page])
        self.assertEqual(result.scan.missing_pages, (2, 3))
        self.assertEqual(result.scan.balance_status, "unchecked")

    def test_unconfirmed_rows_do_not_confirm_a_matching_balance(self):
        with TemporaryDirectory() as folder:
            page2 = self.make_page(folder, 2, 2, "-15,00")
            page1 = self.make_page(folder, 1, 2, "+125,00", checked=True)
        self.assertEqual(inspect_scan_batch([page1, page2]).scan.balance_status, "unchecked")

    def test_mixed_account_and_duplicate_source_fail_closed(self):
        with TemporaryDirectory() as folder:
            page1 = self.make_page(folder, 1, 2, "+125,00")
            page2 = self.make_page(folder, 2, 2, "-15,00", key=("another", *KEY[1:]))
        self.assertEqual(inspect_scan_batch([page1, page2]).scan.page_status, "mixed_statements")
        with self.assertRaisesRegex(ValueError, "duplicate physical"):
            inspect_scan_batch([page1, page1])
        with self.assertRaisesRegex(ValueError, "physical source page"):
            inspect_scan_batch([replace(page1, source=replace(page1.source, physical_page=2))])

    def test_conflicting_versions_of_a_document_must_be_reviewed_separately(self):
        with TemporaryDirectory() as folder:
            page1 = self.make_page(folder, 1, 2, "+125,00")
            replacement_page = self.make_page(folder, 2, 2, "-15,00")
        replacement_page = replace(
            replacement_page,
            source=replace(replacement_page.source, document_id=page1.source.document_id),
        )
        with self.assertRaisesRegex(ValueError, "conflicting revisions"):
            inspect_scan_batch([page1, replacement_page])

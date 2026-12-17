from hashlib import sha256
import io
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from reportlab.pdfgen import canvas

from app.document_store import DocumentStore
from app.finance_scan_archived_source import ScanSource, read_archived_statement_layout, render_archived_statement_sample
from app.finance_scan_sample import render_scan_sample
from app.private_read_aloud import ReadAloudError
from app.v2.storage_runtime import storage_for


@unittest.skipUnless(shutil.which("pdftotext"), "Poppler is needed for the real PDF fixture")
class ArchivedStatementSourceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        payload = io.BytesIO()
        pdf = canvas.Canvas(payload, pagesize=(600, 800))
        pdf.drawString(40, 750, "Synthetic folio one")
        pdf.showPage()
        pdf.drawString(40, 750, "Synthetic folio two")
        pdf.drawString(40, 550, "02.11.2026")
        pdf.drawString(200, 550, "Synthetic booking")
        pdf.drawString(480, 550, "+125,00")
        pdf.save()
        self.original = payload.getvalue()
        self.doc = DocumentStore(root).import_upload(io.BytesIO(self.original), "synthetic.pdf", "scanner")
        self.storage = storage_for(root, "scanner")
        self.selected = ScanSource(self.doc["document_id"], sha256(self.original).hexdigest(), 2)

    def test_extract_from_saved_pdf_without_reupload_and_keep_physical_page(self):
        item = read_archived_statement_layout(self.storage, self.doc, self.selected, language="de")
        self.assertEqual(self.selected, item.source)
        self.assertTrue(item.rows)
        self.assertTrue(all(row.page == 2 for row in item.rows))
        self.assertIn("two", repr(item.rows))
        self.assertNotIn("'one'", repr(item.rows))

    def test_stale_selection_never_enters_extractor(self):
        old = ScanSource(self.doc["document_id"], "f" * 64, 2)
        with patch("app.finance_scan_archived_source.extract_statement_page") as extract:
            with self.assertRaises(ReadAloudError) as err:
                read_archived_statement_layout(self.storage, self.doc, old, language="de")
        self.assertEqual(err.exception.code, "document_changed")
        extract.assert_not_called()

    def test_other_document_never_enters_storage_or_extractor(self):
        other = ScanSource("other-document", self.selected.revision_sha256, 2)
        with patch("app.finance_scan_archived_source.staged_speech_pdf") as staging:
            with self.assertRaises(ReadAloudError) as err:
                read_archived_statement_layout(self.storage, self.doc, other, language="de")
        self.assertEqual(err.exception.code, "document_unavailable")
        staging.assert_not_called()

    @unittest.skipUnless(shutil.which("pdftoppm"), "Poppler rasterizer is required")
    def test_existing_pdf_uses_same_preview_as_an_uploaded_sample(self):
        archived = render_archived_statement_sample(self.storage, self.doc, self.selected, language="de")
        uploaded = render_scan_sample(self.original, 2, language="de")
        self.assertEqual(archived, uploaded)
        self.assertTrue(archived.image)
        self.assertTrue(any(region.kind == "booking_group" and region.page == 2 for region in archived.regions))

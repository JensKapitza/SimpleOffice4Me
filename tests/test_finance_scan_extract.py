import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.finance_scan_extract import extract_statement_page
from app.private_read_aloud import ReadAloudError
from app.reader_page_ocr import bounded_ocr_environment, recognize_pdf_page

PDF_HEADER = b"level\tpage_num\tpar_num\tblock_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
OCR_HEADER = PDF_HEADER.replace(b"par_num\tblock_num", b"block_num\tpar_num")


def layout(header, page, words=True):
    return header + (
        f"1\t{page}\t0\t0\t0\t0\t0\t0\t600\t800\t-1\t\n"
        + (f"5\t{page}\t0\t0\t0\t0\t50\t100\t60\t10\t99\tRechnung\n" if words else "")
    ).encode()


class FinanceScanExtractTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "stage.pdf"
        self.source.write_bytes(b"%PDF-1.6\n")

    def test_scan_helpers_do_not_inherit_application_secrets(self):
        with patch.dict(os.environ, {"PATH": "/usr/bin", "DEMO_PRIVATE_TOKEN": "fixture"}):
            env = bounded_ocr_environment()
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(env["OMP_THREAD_LIMIT"], "1")
        self.assertNotIn("DEMO_PRIVATE_TOKEN", env)

    @patch("app.reader_page_ocr.ocr_subprocess_environment", return_value={})
    @patch("app.reader_page_ocr.shutil.which", side_effect=lambda name: name)
    @patch("app.reader_page_ocr._language_pack", return_value="deu")
    @patch("app.reader_page_ocr._check_raster")
    @patch("app.reader_page_ocr.bounded_tool_output", side_effect=[b"raster", b" A\nB\n"])
    def test_existing_reader_plain_text_mode_is_unchanged(self, run, _check, _lang, _which, _env):
        self.assertEqual(recognize_pdf_page(self.source, 1, "de"), "A\nB")
        args, kwargs = run.call_args
        self.assertEqual(args[0][-2:], ["--psm", "3"])
        self.assertEqual(kwargs["payload"], b"raster")

    @patch("app.finance_scan_extract.shutil.which", return_value="/usr/bin/pdftotext")
    @patch("app.finance_scan_extract.recognize_pdf_page_words")
    @patch("app.finance_scan_extract.bounded_tool_output")
    def test_native_first_and_ocr_keeps_physical_page(self, pdf, ocr, _which):
        pdf.return_value = layout(PDF_HEADER, 2)
        text, = extract_statement_page(self.source, 2)
        self.assertEqual((text.page, text.source, text.text), (2, "pdf_text", "Rechnung"))
        ocr.assert_not_called()
        pdf.return_value = layout(PDF_HEADER, 2, words=False)
        ocr.return_value = layout(OCR_HEADER, 1)
        raster, = extract_statement_page(self.source, 2)
        self.assertEqual((raster.page, raster.source, raster.text), (2, "local_ocr", "Rechnung"))

    @patch("app.finance_scan_extract.shutil.which", return_value="/usr/bin/pdftotext")
    @patch("app.finance_scan_extract.recognize_pdf_page_words")
    @patch("app.finance_scan_extract.bounded_tool_output")
    def test_does_not_run_ocr_after_text_helper_timeout(self, pdf, ocr, _which):
        pdf.side_effect = ReadAloudError("read_aloud_timeout", 503)
        with self.assertRaises(ReadAloudError):
            extract_statement_page(self.source, 1)
        ocr.assert_not_called()

    @patch("app.finance_scan_extract.recognize_pdf_page_words")
    def test_file_shape_and_page_rejected_before_running_tools(self, ocr):
        with self.assertRaises(ValueError):
            extract_statement_page(self.source, 0)
        self.source.write_bytes(b"not a PDF")
        with self.assertRaises(ValueError):
            extract_statement_page(self.source, 1, force_ocr=True)
        ocr.assert_not_called()

    @patch("app.finance_scan_extract.shutil.which", return_value="/usr/bin/pdftotext")
    @patch("app.finance_scan_extract.recognize_pdf_page_words")
    @patch("app.finance_scan_extract.bounded_tool_output")
    def test_review_criterion_uses_one_source_and_retains_native_on_empty_ocr(self, pdf, ocr, _which):
        pdf.return_value = layout(PDF_HEADER, 1)
        ocr.return_value = layout(OCR_HEADER, 1, words=False)
        text, = extract_statement_page(self.source, 1, usable=lambda rows: len(rows) >= 2)
        self.assertEqual(text.source, "pdf_text")
        ocr.assert_called_once()

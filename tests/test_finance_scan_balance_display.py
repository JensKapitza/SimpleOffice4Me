"""Read-only, source-linked statement balance tests."""
from io import BytesIO
import shutil
import unittest

from reportlab.pdfgen import canvas

from app.finance_scan_balance_display import ShownBalance, shown_balance
from app.finance_scan_layout import LayoutRow, LayoutWord
from app.finance_scan_sample import render_scan_sample


class FinanceScanBalanceDisplayTests(unittest.TestCase):
    def test_ocr_source_is_preserved_and_unclear_amount_is_not_guessed(self):
        def row(text):
            return LayoutRow(2, "local_ocr", (LayoutWord(text, .2, .2, .1, .02),))

        bounds = [0, 0, .5, .5]
        start = row("Anfangssaldo −1.234,56 EUR")
        self.assertEqual(shown_balance([start], bounds, "opening"),
                         ShownBalance(-123456, "EUR", "local_ocr", 2, 1))
        self.assertIsNone(shown_balance([start, row("Alter Saldo 500,00 EUR")], bounds, "opening"))
        self.assertIsNone(shown_balance([row("Anfangssaldo 1.OO0,00 EUR")], bounds, "opening"))
        self.assertIsNone(shown_balance([start], [.51, 0, 1, .5], "opening"))

    @unittest.skipUnless(shutil.which("pdftotext") and shutil.which("pdftoppm"), "local Poppler required")
    def test_native_pdf_opening_and_closing_regions_show_exact_source(self):
        output = BytesIO()
        pdf = canvas.Canvas(output, pagesize=(400, 600))
        pdf.drawString(40, 550, "Alter Saldo 1.234,56 EUR")
        pdf.drawString(40, 380, "05.11.2026 Blaue Kiste")
        pdf.drawString(275, 380, "-5,00")
        pdf.drawString(40, 50, "Endsaldo 1.229,56 EUR")
        pdf.showPage()
        pdf.save()
        sample = render_scan_sample(output.getvalue(), 1, language="de")
        start = shown_balance(sample.recognized_rows, [0, 0, .65, .15], "opening")
        finish = shown_balance(sample.recognized_rows, [0, .85, .65, 1], "closing")
        self.assertEqual(start, ShownBalance(123456, "EUR", "pdf_text", 1, 1))
        self.assertEqual(finish, ShownBalance(122956, "EUR", "pdf_text", 1, 3))

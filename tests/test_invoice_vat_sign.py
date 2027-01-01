"""Reject negative VAT before rounding and canonicalize signed zero."""
from decimal import Decimal
import unittest

from app.invoice_line_amounts import calculate_line_amounts, invoice_totals


class InvoiceVatSignTests(unittest.TestCase):
    def test_negative_vat_is_invalid_even_if_it_rounds_to_zero(self):
        for rate in ("-0.001", "-0,0049", "-1e-32", "-19"):
            with self.subTest(rate=rate), self.assertRaises(ValueError):
                calculate_line_amounts("1", "100", rate, "0", 1)

    def test_zero_vat_is_canonical_and_positive_rounding_is_unchanged(self):
        for rate in ("-0", "-0.000", "0.0049", "0"):
            with self.subTest(rate=rate):
                result = calculate_line_amounts("1", "100", rate, "0", 1)
                self.assertEqual(str(result[2]), "0.00")
                self.assertEqual(result[-3:], (Decimal("100.00"), Decimal("0.00"), Decimal("100.00")))
                totals = invoice_totals([{"vat_rate": str(result[2]), "net_total": str(result[-3]),
                                          "tax_total": str(result[-2])}])
                self.assertEqual(totals["vat_groups"], {"0.00": {"basis": "100.00", "tax": "0.00"}})
        self.assertEqual(calculate_line_amounts("1", "100", "0.005", "0", 1)[-3:],
                         (Decimal("100.00"), Decimal("0.01"), Decimal("100.01")))

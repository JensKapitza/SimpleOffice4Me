"""Invoice inputs must obey the same bounded decimal syntax as the preview."""
from decimal import Decimal
import unittest

from app.invoice_line_amounts import calculate_line_amounts, money, quantity


class InvoiceInputBoundsTests(unittest.TestCase):
    def test_all_columns_reject_non_preview_decimal_syntax(self):
        for column in range(4):
            for invalid in ("1_0", "\u0661", "0" * 64 + "1", "1e-33", "0e33"):
                args = ["1", "40", "19", "0"]
                args[column] = invalid
                with self.subTest(column=column, invalid=invalid), self.assertRaises(ValueError):
                    calculate_line_amounts(*args, 1)

    def test_valid_inputs_and_boundaries_round_as_before(self):
        for args, expected in (
            (("+0,5", "-1.005", "19.", ".0"), ("-0.51", "-0.10", "-0.61")),
            (("0" * 63 + "1", "1e-32", "0e32", "100"), ("0.00", "0.00", "0.00")),
            (("1", "40", "19", ""), ("40.00", "7.60", "47.60")),
        ):
            with self.subTest(args=args):
                self.assertEqual(calculate_line_amounts(*args, 1)[-3:], tuple(map(Decimal, expected)))

    def test_shared_non_invoice_parsers_are_unchanged(self):
        self.assertEqual(money("1_0"), Decimal("10.00"))
        self.assertEqual(quantity("1_0"), Decimal("10"))

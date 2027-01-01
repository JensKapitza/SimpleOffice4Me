"""Reject invalid line amounts before a draft can be persisted."""
from decimal import Decimal
import unittest

from app.invoice_line_amounts import calculate_line_amounts, money, quantity


class InvoiceLineAmountsTests(unittest.TestCase):
    def test_nonfinite_values_rejected_in_every_column(self):
        for column in range(4):
            for invalid in ("NaN", "sNaN", "Infinity", "-Infinity"):
                args = ["1", "40", "19", "0"]
                args[column] = invalid
                with self.subTest(column=column, invalid=invalid):
                    with self.assertRaises(ValueError):
                        calculate_line_amounts(*args, 1)

    def test_invalid_or_unrepresentable_amounts_rejected(self):
        for args in (("1", "bad", "19", "0"), ("1e100", "1", "19", "0"),
                     ("1", "1e100", "19", "0"), ("1", "1", "1e100", "0"),
                     ("1e20", "1e20", "19", "0"), ("1", "1", "19", "101"),
                     ("0", "1", "19", "0"), ("1", "1", "-19", "0")):
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    calculate_line_amounts(*args, 1)

    def test_valid_discount_and_negative_price_keep_rounding(self):
        for args, expected in (
            (("0,25", "40", "19", ""), ("10.00", "1.90", "11.90")),
            (("1", "0.03", "19", "0"), ("0.03", "0.01", "0.04")),
            (("1", "-0.05", "19", "50"), ("-0.03", "-0.01", "-0.04")),
            (("1", "1.005", "0", "100"), ("0.00", "0.00", "0.00")),
        ):
            with self.subTest(args=args):
                self.assertEqual(tuple(map(Decimal, expected)), calculate_line_amounts(*args, 1)[-3:])

    def test_shared_money_rejects_nonfinite_and_preserves_rounding(self):
        for value in ("NaN", "sNaN", "Infinity", "1e100"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                money(value)
        self.assertEqual(Decimal("-1.01"), money("-1,005"))

    def test_quantity_must_remain_positive_at_storage_precision(self):
        for value in ("0.0004", "0,00049", "1e-10"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                quantity(value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                calculate_line_amounts(value, "1000", "19", "0", 1)
        self.assertEqual(quantity("0.0005"), Decimal("0.001"))
        self.assertEqual(calculate_line_amounts("0.0005", "1000", "19", "0", 1)[-3:],
                         (Decimal("1.00"), Decimal("0.19"), Decimal("1.19")))

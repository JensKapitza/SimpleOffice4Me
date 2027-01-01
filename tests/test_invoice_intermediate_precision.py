"""Keep server invoice rounding consistent with the exact browser preview."""
from decimal import Decimal, getcontext
import unittest

from app.invoice_line_amounts import calculate_line_amounts, format_line_discount


class InvoiceIntermediatePrecisionTests(unittest.TestCase):
    def test_round_only_after_exact_discount_and_vat_arithmetic(self):
        cases = (
            (("1", "0.05", "19", "50.0000000000000000000000000001"), ("0.02", "0.00", "0.02")),
            (("1", "-0.05", "19", "50.0000000000000000000000000001"), ("-0.02", "0.00", "-0.02")),
            (("1e10", "1e20", "0", "99.9999999999999999999999999999"), ("1.00", "0.00", "1.00")),
            (("1", "950326806185091239377836.78", "76.74", "0"),
             ("950326806185091239377836.78", "729280791066439017098551.94", "1679607597251530256476388.72")),
            (("0.5", "0.01", "0", "1e-32"), ("0.00", "0.00", "0.00")),
        )
        precision = getcontext().prec
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(tuple(map(Decimal, expected)), calculate_line_amounts(*args, 1)[-3:])
                self.assertEqual(getcontext().prec, precision)

    def test_discount_precision_bound_and_stored_amount_limit(self):
        for args in (("1", "1", "0", "1e-33"), ("1", "1", "0", "0." + "1" * 63),
                     ("1", "1", "0", "0." + "1" * 40 + "e-32"),
                     ("1", "6e25", "100", "0"), ("1e20", "1e20", "0", "0")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                calculate_line_amounts(*args, 1)
        self.assertEqual(calculate_line_amounts("1e20", "1e20", "0", "100", 1)[-3:],
                         (Decimal("0.00"),) * 3)

    def test_exact_discount_survives_storage_and_reload(self):
        for raw in ("50.0000000000000000000000000001", "1e-32", "0." + "0" * 61 + "1", "100.000"):
            with self.subTest(raw=raw):
                original = calculate_line_amounts("0.5", "0.01", "19", raw, 1)
                stored = format_line_discount(original[3])
                self.assertEqual(Decimal(stored), Decimal(raw))
                self.assertEqual(original, calculate_line_amounts("0.5", "0.01", "19", stored, 1))

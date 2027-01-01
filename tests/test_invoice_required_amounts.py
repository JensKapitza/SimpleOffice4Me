"""Empty required line amounts are not explicit zero amounts."""
from decimal import Decimal
import unittest

from app.invoice_line_amounts import calculate_line_amounts, money


class InvoiceRequiredAmountsTests(unittest.TestCase):
    def test_required_line_fields_reject_blank_values(self):
        for column in range(3):
            for blank in ("", " \t", None):
                args = ["1", "40", "19", ""]
                args[column] = blank
                with self.subTest(column=column, blank=blank), self.assertRaises(ValueError):
                    calculate_line_amounts(*args, 1)

    def test_explicit_zero_and_optional_discount_remain_supported(self):
        for zero in ("0", "0,00", 0, Decimal("0")):
            with self.subTest(zero=zero):
                self.assertEqual((Decimal("0.00"),) * 3,
                                 calculate_line_amounts("1", zero, zero, "", 1)[-3:])
        self.assertEqual((Decimal("40.00"), Decimal("0.00"), Decimal("40.00")),
                         calculate_line_amounts("1", "40", "0", "", 1)[-3:])
        self.assertEqual(Decimal("0.00"), money(""))

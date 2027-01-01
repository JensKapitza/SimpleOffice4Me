"""Invoice totals must retain cents or reject an unrepresentable result."""
import unittest
from decimal import getcontext

from app.invoice_line_amounts import invoice_totals


class InvoiceAggregateAmountsTests(unittest.TestCase):
    @staticmethod
    def line(net, tax="0.00", vat="0.00"):
        return {"net_total": net, "tax_total": tax, "vat_rate": vat}

    def test_exact_cents_after_large_intermediate_total(self):
        lines = [self.line("99999999999999999999999999.99"),
                 self.line("0.02"), self.line("-99999999999999999999999999.99")]
        for order in (lines, list(reversed(lines))):
            with self.subTest(order=order):
                totals = invoice_totals(order)
                self.assertEqual("0.02", totals["net"])
                self.assertEqual("0.02", totals["gross"])
                self.assertEqual("0.02", totals["vat_groups"]["0.00"]["basis"])

    def test_overflow_rejected_for_net_gross_and_vat_groups(self):
        large = "99999999999999999999999999.99"
        cases = ([self.line(large), self.line("0.01")],
                 [self.line(large), self.line("0.00", "0.01", "19.00")],
                 [self.line(large), self.line("0.01"), self.line("-0.01", vat="19.00")],
                 [self.line("0.00", large, "19.00"), self.line("0.00", "0.01", "19.00")])
        precision = getcontext().prec
        for lines in cases:
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                invoice_totals(lines)
        self.assertEqual(precision, getcontext().prec)

    def test_normal_groups_and_negative_amounts(self):
        totals = invoice_totals([self.line("0.03", "0.01", "19.00"),
                                 self.line("0.03", "0.01", "19.00"),
                                 self.line("-0.01", "0.00", "0.00")])
        self.assertEqual(("0.05", "0.02", "0.07", "0.07"),
                         tuple(totals[key] for key in ("net", "tax", "gross", "due")))
        self.assertEqual({"basis": "0.06", "tax": "0.02"}, totals["vat_groups"]["19.00"])

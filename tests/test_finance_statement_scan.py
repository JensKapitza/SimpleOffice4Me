import unittest

from app.finance_statement_scan import Folio, ScanPage, inspect_scan, read_folio


KEY = ("test-account", "0007", "2026-01", "EUR")


def page(number, total=3, rows=None, start=None, end=None, key=KEY):
    return ScanPage(key, Folio(number, total) if number is not None else None, rows, start, end)


class FinanceStatementScanTests(unittest.TestCase):
    def test_known_layout_folios(self):
        for label in ("1/3", "Seite 1 von 3", "Blatt 1 / 3", "Page 1 of 3"):
            with self.subTest(label=label):
                self.assertEqual(read_folio([label]), Folio(1, 3))

    def test_reference_and_dates_are_not_folios(self):
        self.assertIsNone(read_folio(["Referenz 1/3", "01/03/2026", "Rechnung 1 / 3"]))

    def test_invalid_or_multiple_folios_are_not_guessed(self):
        for lines in (["Seite 2 von 1"], ["1/101"], ["0/3"], ["1/3", "2/3"]):
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                read_folio(lines)

    def test_missing_pages_explicitly_reported(self):
        result = inspect_scan([page(1)])
        self.assertEqual((result.page_status, result.missing_pages), ("missing", (2, 3)))
        self.assertEqual(result.balance_status, "unchecked")

    def test_unsorted_pages_and_signed_cent_arithmetic(self):
        result = inspect_scan([
            page(3, rows=(-5, 7), start=150, end=152),
            page(1, rows=(400, -300), start=0, end=100),
            page(2, rows=(50,), start=100, end=150),
        ])
        self.assertEqual(result.ordered_indices, (1, 2, 0))
        self.assertEqual((result.page_status, result.balance_status), ("complete", "balanced"))

    def test_wrong_transfer_detected_even_when_grand_total_fits(self):
        result = inspect_scan([
            page(1, rows=(20,), start=0, end=20),
            page(2, rows=(10,), start=21, end=31),
            page(3, rows=(20,), start=30, end=50),
        ])
        self.assertEqual(result.balance_status, "mismatch")

    def test_wrong_running_total_without_explicit_page_opening(self):
        result = inspect_scan([
            page(1, rows=(20,), start=0),
            page(2, rows=(10,), end=31),
            page(3, rows=(20,), end=50),
        ])
        self.assertEqual(result.balance_status, "mismatch")

    def test_missing_recognition_does_not_count_as_zero(self):
        self.assertEqual(inspect_scan([page(1, 1, None, 50, 50)]).balance_status, "unchecked")
        self.assertEqual(inspect_scan([page(1, 1, (), 50, 50)]).balance_status, "balanced")

    def test_missing_position_duplicate_and_mixed_statement(self):
        self.assertEqual(inspect_scan([page(1), page(None)]).page_status, "unknown")
        self.assertEqual(inspect_scan([page(1), page(1)]).page_status, "conflicting_folios")
        self.assertEqual(inspect_scan([page(1), page(2, 2)]).page_status, "conflicting_folios")
        self.assertEqual(inspect_scan([page(1), page(2, key=("other", *KEY[1:]))]).page_status,
                         "mixed_statements")
        self.assertEqual(inspect_scan([page(1, key=None)]).page_status, "unconfirmed_statement")

    def test_invalid_input_count_is_bounded(self):
        for pages in ([], [page(1)] * 101):
            with self.assertRaises(ValueError):
                inspect_scan(pages)

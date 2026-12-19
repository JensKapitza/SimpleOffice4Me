import unittest

from app.finance_scan_layout import LayoutRow, LayoutWord
from app.finance_scan_rows import parse_scan_cents, parse_statement_rows


SIGNED = {"date": (0.03, 0.13), "number": (0.13, 0.23), "counterparty": (0.23, 0.38),
          "purpose": (0.38, 0.70), "amount": (0.70, 0.91)}
SPLIT = {field: region for field, region in SIGNED.items() if field != "amount"}
SPLIT.update(debit=(0.70, 0.82), credit=(0.82, 0.91))


def line(y, *items, page=1):
    return LayoutRow(page, "pdf_text", tuple(LayoutWord(text, x, y, 0.02, 0.01) for x, text in items))


class FinanceScanRowTests(unittest.TestCase):
    def test_strict_german_cents_and_preserved_unicode_minus(self):
        for raw, expected in (("−39,90", -3990), ("+1.285,10", 128510), ("0,00", 0), ("-1,05", -105)):
            with self.subTest(raw=raw):
                self.assertEqual(parse_scan_cents(raw), expected)
        for raw in ("I,00", "12,005", "12.00", "12,0", "12 Euro", "(3,00)", "١,٠٠"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_scan_cents(raw)

    def test_continuation_keeps_both_source_references(self):
        rows = [line(0.10, (.05, "Konto K-001")),
                line(.30, (.05, "04.11.2026"), (.14, "0042"), (.25, "Papierhaus"), (.4, "Material"),
                     (.80, "−39,90")),
                line(.32, (.40, "Bestellung 09/26")),
                line(.85, (.4, "Übertrag"))]
        draft, = parse_statement_rows(rows, SIGNED, top=.25, bottom=.65)
        self.assertEqual((draft.booking_date, draft.amount_cents, draft.warnings), ("2026-11-04", -3990, ()))
        self.assertEqual(draft.cells["number"], "0042")
        self.assertEqual(draft.cells["purpose"], "Material Bestellung 09/26")
        self.assertEqual([(e.page, e.row_number, e.source) for e in draft.evidence],
                         [(1, 2, "pdf_text"), (1, 3, "pdf_text")])

    def test_debit_credit_and_conflicting_two_column_amounts(self):
        rows = [line(.30, (.05, "04.11.2026"), (.77, "39,90")),
                line(.40, (.05, "05.11.2026"), (.86, "+125,00")),
                line(.50, (.05, "06.11.2026"), (.77, "1,00"), (.86, "2,00")),
                line(.60, (.05, "07.11.2026"), (.86, "−2,00"))]
        parsed = parse_statement_rows(rows, SPLIT, top=.25, bottom=.7)
        self.assertEqual([r.amount_cents for r in parsed], [-3990, 12500, None, None])
        self.assertIn("invalid_amount", parsed[2].warnings)
        self.assertIn("invalid_amount", parsed[3].warnings)

    def test_combined_party_and_purpose_split_and_unsplit_original(self):
        combined = {k: v for k, v in SIGNED.items() if k not in {"counterparty", "purpose"}}
        combined["party_and_purpose"] = (.23, .70)
        rows = [line(.30, (.05, "04.11.2026"), (.25, "Papierhaus"), (.35, "/"), (.44, "Material"),
                     (.80, "−39,90")),
                line(.32, (.30, "Bestellung 09/26")),
                line(.42, (.05, "05.11.2026"), (.24, "Nicht trennbar"), (.80, "+9,00"))]
        first, second = parse_statement_rows(rows, combined, top=.25, bottom=.65)
        self.assertEqual(first.cells["counterparty"], "Papierhaus")
        self.assertEqual(first.cells["purpose"], "Material Bestellung 09/26")
        self.assertEqual(len(first.evidence), 2)
        self.assertEqual(second.cells["party_and_purpose"], "Nicht trennbar")
        self.assertEqual(second.warnings, ("unsplit_party_purpose",))

    def test_far_purpose_only_footer_is_not_appended(self):
        rows = [line(.30, (.05, "04.11.2026"), (.4, "Material"), (.80, "−39,90")),
                line(.32, (.40, "Bestellung 09/26")),
                line(.51, (.40, "Kundenhinweis zum Jahresende"))]
        first, footer = parse_statement_rows(rows, SIGNED, top=.25, bottom=.65)
        self.assertEqual(first.cells["purpose"], "Material Bestellung 09/26")
        self.assertEqual(len(first.evidence), 2)
        self.assertIn("invalid_date", footer.warnings)
        self.assertEqual(footer.evidence[0].raw_text, "Kundenhinweis zum Jahresende")

    def test_incomplete_date_and_unmapped_word_retained_for_review(self):
        rows = [line(.30, (.05, "04.11."), (.8, "−39,90"), (.95, "x"))]
        parsed, = parse_statement_rows(rows, SIGNED, top=.25, bottom=.65)
        self.assertEqual(set(parsed.warnings), {"invalid_date", "unmapped_word"})
        self.assertIsNone(parsed.booking_date)
        self.assertIn("x", parsed.evidence[0].raw_text)

    def test_yearless_date_keeps_nearby_purpose_and_warning_without_inventing_year(self):
        rows = [line(.30, (.05, "04.11."), (.4, "Material"), (.80, "−39,90")),
                line(.32, (.40, "Bestellung 09/26")),
                line(.34, (.40, "Kostenstelle A")),
                line(.51, (.40, "Kundenhinweis zum Jahresende"))]
        draft, footer = parse_statement_rows(rows, SIGNED, top=.25, bottom=.65)
        self.assertIsNone(draft.booking_date)
        self.assertEqual(draft.warnings, ("invalid_date",))
        self.assertEqual(draft.cells["date"], "04.11.")
        self.assertEqual(draft.amount_cents, -3990)
        self.assertEqual(draft.cells["purpose"], "Material Bestellung 09/26 Kostenstelle A")
        self.assertEqual([(e.page, e.row_number) for e in draft.evidence], [(1, 1), (1, 2), (1, 3)])
        self.assertEqual(footer.evidence[0].raw_text, "Kundenhinweis zum Jahresende")

    def test_bad_partial_dates_and_other_warnings_do_not_merge_continuations(self):
        for date, amount in (("31.02.", "1,00"), ("X4.11.", "1,00"),
                             ("04.11.", "unclear"), ("04.11.2026", "unclear")):
            with self.subTest(date=date, amount=amount):
                rows = [line(.30, (.05, date), (.4, "Material"), (.80, amount)),
                        line(.32, (.4, "Unzugeordnete Zeile"))]
                first, second = parse_statement_rows(rows, SIGNED, top=.25, bottom=.65)
                self.assertEqual(first.cells["purpose"], "Material")
                self.assertEqual(second.evidence[0].raw_text, "Unzugeordnete Zeile")

    def test_invalid_profiles_and_mixed_pages_rejected(self):
        with self.assertRaises(ValueError):
            parse_statement_rows([], SIGNED | {"debit": (.70, .8)}, top=.25, bottom=.65)
        with self.assertRaises(ValueError):
            parse_statement_rows([], SIGNED | {"purpose": (.2, .7)}, top=.25, bottom=.65)
        with self.assertRaises(ValueError):
            parse_statement_rows([line(.30, (.05, "x")), line(.30, (.05, "x"), page=2)],
                                 SIGNED, top=.25, bottom=.65)

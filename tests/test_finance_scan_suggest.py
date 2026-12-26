import unittest

from app.finance_scan_layout import LayoutRow, LayoutWord
from app.finance_scan_suggest import propose_statement_regions


def line(y, *words, page=1):
    return LayoutRow(page, "pdf_text", tuple(LayoutWord(text, x, y, .037, .014) for x, text in words))


class FinanceScanSuggestTests(unittest.TestCase):
    def test_folio_and_title_same_line_kept_separate(self):
        regions = propose_statement_regions([line(
            .06, (.08, "Musterbank"), (.76, "Seite"), (.84, "1"), (.88, "/"), (.92, "2"),
        )])
        folio, = regions
        self.assertEqual((folio.kind, folio.row_numbers), ("folio", (1,)))
        self.assertEqual(folio.bounds[0], .76)

    def test_standalone_folio_can_be_split_by_ocr(self):
        regions = propose_statement_regions([line(.86, (.12, "1"), (.16, "/"), (.20, "3"))])
        self.assertEqual([(r.kind, r.row_numbers) for r in regions], [("folio", (1,))])

    def test_wrap_but_not_remote_footer_becomes_part_of_booking(self):
        regions = propose_statement_regions([
            line(.15, (.10, "Konto"), (.19, "K-1")),
            line(.30, (.08, "03.11.2026"), (.32, "Material"), (.82, "-39,90")),
            line(.324, (.32, "Bestellung 09/26")),
            line(.488, (.32, "Werbetext")),
            line(.55, (.10, "Übertrag"), (.25, "1.285,10")),
        ])
        self.assertEqual([r.kind for r in regions], ["identity", "balance", "booking_table", "booking_group"])
        booking = regions[-1]
        self.assertEqual(booking.row_numbers, (2, 3))
        self.assertEqual(len(booking.line_bounds), 2)

    def test_ocr_uncertainty_never_invents_booking_region(self):
        regions = propose_statement_regions([
            line(.21, (.08, "03.11.2026"), (.82, "I,90")),
            line(.35, (.08, "04.11."), (.82, "19,90")),
            line(.43, (.08, "Seite"), (.21, "1/2")),
        ])
        self.assertEqual(regions, ())

    def test_exact_balance_labels_keep_old_and_ocr_transliterated_rows_separate(self):
        for label in ("Zwischensaldo", "SaldoVortrag", "UEBERTRAG", "Übertrag"):
            with self.subTest(label=label):
                regions = propose_statement_regions([
                    line(.30, (.08, "03.11.2026"), (.32, "Material"), (.82, "-39,90")),
                    line(.32, (.32, label), (.82, "1.285,10")),
                    line(.34, (.32, "Footer is not a continuation")),
                ])
                self.assertEqual([(r.kind, r.row_numbers) for r in regions],
                                 [("balance", (2,)), ("booking_table", (1,)), ("booking_group", (1,))])

    def test_similar_counterparty_words_do_not_invent_balance_regions(self):
        for label in ("Überweisung", "Uebertragung", "Saldoänderung", "Zwischensaldoanzeige"):
            with self.subTest(label=label):
                self.assertEqual((), propose_statement_regions([line(.32, (.32, label), (.82, "1.285,10"))]))

    def test_mixed_pages_rejected(self):
        with self.assertRaises(ValueError):
            propose_statement_regions([line(.05, (.90, "1/2")), line(.05, (.90, "2/2"),page=2)])

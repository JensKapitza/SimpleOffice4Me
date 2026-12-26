import unittest

from app.finance_scan_layout import crop_rows, parse_word_layout


HEADER = b"level\tpage_num\tpar_num\tblock_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
PAGE = "1\t1\t0\t0\t0\t0\t0\t0\t600\t800\t-1\t"
PAGE2 = PAGE.replace("1\t1\t", "1\t2\t", 1)


def word(text, x, y, *, page=1, block=0, width=50, height=10):
    return f"5\t{page}\t0\t{block}\t0\t0\t{x}\t{y}\t{width}\t{height}\t93\t{text}"


def tsv(*rows, ocr=False):
    header = HEADER.replace(b"par_num\tblock_num", b"block_num\tpar_num") if ocr else HEADER
    return header + "\n".join(rows).encode("utf-8")


class FinanceScanLayoutTests(unittest.TestCase):
    def test_position_not_poppler_block_order_combines_columns(self):
        rows = parse_word_layout(tsv(
            PAGE, word("12,00", 430, 120, block=0),
            word("Änderung", 140, 121, block=1), word("01.12.2026", 40, 120, block=2),
            word("02.12.2026", 40, 143), word("-1,00", 430, 144, block=3),
        ), source="pdf_text")[1]
        self.assertEqual([r.text for r in rows], ["01.12.2026 Änderung 12,00", "02.12.2026 -1,00"])
        self.assertAlmostEqual(rows[0].words[1].x, 140 / 600)

    def test_poppler_second_page_marker_is_not_a_coordinate_origin(self):
        second_marker = "1\t2\t0\t0\t0\t0\t415\t154.71\t600\t800\t-1\t###PAGE###"
        raw = tsv(PAGE, second_marker, word("Müller", 40, 73, page=2))
        parsed = parse_word_layout(raw, source="pdf_text")
        self.assertAlmostEqual(parsed[2][0].words[0].x, 40 / 600)
        self.assertAlmostEqual(parsed[2][0].words[0].y, 73 / 800)
        with self.assertRaises(ValueError):
            parse_word_layout(tsv(PAGE, second_marker, ocr=True), source="local_ocr")

    def test_tesseract_empty_page_and_source_page_retained(self):
        parsed = parse_word_layout(tsv(PAGE, PAGE2, word("Blatt 2 / 2", 40, 780, page=2), ocr=True),
                                   source="local_ocr")
        self.assertEqual(parsed[1], ())
        self.assertEqual(parsed[2][0].page, 2)
        self.assertEqual(parsed[2][0].source, "local_ocr")
        self.assertEqual(parsed[2][0].text, "Blatt 2 / 2")

    def test_no_horizontal_clustering_across_close_rows(self):
        rows = parse_word_layout(tsv(
            PAGE, word("A", 40, 100), word("B", 80, 103),
            word("C", 80, 106), word("D", 120, 109), ocr=True,
        ), source="local_ocr")[1]
        self.assertEqual([r.text for r in rows], ["A B", "C D"])

    def test_missing_page_and_bad_coordinates_rejected(self):
        for data in (tsv(word("A", 30, 30)), tsv(PAGE, word("B", "nan", 30)),
                     tsv(PAGE, word("C", 30, 30, width=2000)), tsv(PAGE, PAGE)):
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_word_layout(data, source="pdf_text")

    def test_saved_region_separates_folio_from_title_on_same_row(self):
        rows = parse_word_layout(tsv(
            PAGE, word("Bank", 40, 35), word("Seite 1 / 2", 460, 36),
        ), source="pdf_text")[1]
        part, = crop_rows(rows, left=.70, right=1, top=0, bottom=.10)
        self.assertEqual((part.page, part.source, part.text), (1, "pdf_text", "Seite 1 / 2"))
        self.assertEqual(part.words[0], rows[0].words[1])
        with self.assertRaises(ValueError):
            crop_rows(rows, left=.9, right=.8, top=0, bottom=.10)

    def test_oversized_extractor_output_rejected(self):
        with self.assertRaises(ValueError):
            parse_word_layout(b"x" * (4 * 1024 * 1024 + 1), source="pdf_text")

import unittest

from app.vcard_utils import split_vcard_file, validate_single_vcard


class VcardGroupedEnvelopeTests(unittest.TestCase):
    def test_vcard3_allows_optional_group_on_each_outer_marker(self):
        fields = ["item.FN:Example", "N:Example;;;;", "item.X-TEST:keep  "]
        for begin in ("BEGIN:VCARD", "book-1.begin:vcard"):
            for end in ("END:VCARD", "book-2.end:vcard"):
                with self.subTest(begin=begin, end=end):
                    card = "\r\n".join([begin, *fields, "VERSION:3.0", end, ""])
                    self.assertEqual([card], split_vcard_file(card))
                    lines, version = validate_single_vcard(card)
                    self.assertEqual("3.0", version)
                    self.assertEqual([begin, "VERSION:3.0", *fields, end], lines)

    def test_mixed_file_preserves_cards_and_folded_values(self):
        first = "a.BEGIN:VCARD\r\nVERSION:3.0\r\nFN:First\r\nNOTE:literal\r\n a.END:VCARD\r\na.END:VCARD\r\n"
        second = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Second\r\nEND:VCARD\r\n"
        cards = split_vcard_file("\ufeff" + first + second)
        self.assertEqual([first, second], cards)
        self.assertIn("NOTE:literala.END:VCARD", validate_single_vcard(cards[0])[0])
        self.assertEqual("4.0", validate_single_vcard(cards[1])[1])

    def test_vcard4_still_rejects_grouped_markers(self):
        for begin, end in (("a.BEGIN:VCARD", "END:VCARD"),
                           ("BEGIN:VCARD", "a.END:VCARD"),
                           ("a.BEGIN:VCARD", "a.END:VCARD")):
            with self.subTest(begin=begin, end=end):
                card = f"{begin}\nVERSION:4.0\nFN:Example\n{end}\n"
                with self.assertRaises(ValueError):
                    validate_single_vcard(card)
                with self.assertRaises(ValueError):
                    for record in split_vcard_file(card):
                        validate_single_vcard(record)

    def test_bad_groups_and_nested_markers_remain_rejected(self):
        for begin in (".BEGIN:VCARD", "a_b.BEGIN:VCARD", "a.b.BEGIN:VCARD",
                      "a.BEGIN;X=1:VCARD", "a.BEGIN:OTHER"):
            card = f"{begin}\nVERSION:3.0\nFN:Example\nEND:VCARD\n"
            with self.subTest(begin=begin):
                with self.assertRaises(ValueError):
                    validate_single_vcard(card)
                with self.assertRaises(ValueError):
                    split_vcard_file(card)
        for inner in ("a.BEGIN:VCARD", "a.END:VCARD", "a.END;X=1:VCARD"):
            card = f"a.BEGIN:VCARD\nVERSION:3.0\nFN:Example\n{inner}\na.END:VCARD\n"
            with self.subTest(inner=inner):
                with self.assertRaises(ValueError):
                    validate_single_vcard(card)
                with self.assertRaises(ValueError):
                    for record in split_vcard_file(card):
                        validate_single_vcard(record)

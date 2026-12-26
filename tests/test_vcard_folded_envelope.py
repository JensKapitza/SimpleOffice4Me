import unittest

from app.vcard_utils import split_vcard_file, validate_single_vcard


class VcardFoldedEnvelopeTests(unittest.TestCase):
    def test_folded_outer_markers_preserve_physical_lines(self):
        first = ("group.BE\r\n GIN:VC\r\n\tARD\r\nVERSION:3.0\r\n"
                 "FN:Example\r\nNOTE:keep\r\n  space\r\ngroup.END:VC\r\n ARD\r\n")
        second = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Second\r\nEND:VCARD\r\n"
        for sep in ("\r\n", "\n", "\r"):
            with self.subTest(sep=repr(sep)):
                cards = split_vcard_file("\ufeff" + (first + second).replace("\r\n", sep))
                self.assertEqual([first, second], cards)
                self.assertEqual((["group.BEGIN:VCARD", "VERSION:3.0", "FN:Example",
                                   "NOTE:keep space", "group.END:VCARD"], "3.0"),
                                 validate_single_vcard(cards[0]))

    def test_folded_ungrouped_markers_match_single_card_validation(self):
        card = "BEGIN:VC\r\n ARD\r\nVERSION:4.0\r\nFN:Example\r\nEND:VC\r\n\tARD\r\n"
        self.assertEqual([card], split_vcard_file(card))
        self.assertEqual("4.0", validate_single_vcard(card)[1])

    def test_folded_nested_begin_and_extended_end_are_not_boundaries(self):
        start = "BEGIN:VCARD\nVERSION:3.0\nFN:Example\n"
        for content in (start + "a.BE\n GIN:VCARD\nEND:VCARD\n",
                        start + "END:VCARD\n extra\n",
                        start + "END:VCARD\n extra\n" + start + "END:VCARD\n"):
            with self.subTest(content=content), self.assertRaises(ValueError):
                split_vcard_file(content)

    def test_empty_continuation_after_end_is_not_silently_discarded(self):
        card = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Example\r\nEND:VCARD\r\n \r\n"
        with self.assertRaises(ValueError):
            for record in split_vcard_file(card):
                validate_single_vcard(record)

    def test_folded_grouped_vcard4_remains_invalid(self):
        card = "a.BE\n GIN:VCARD\nVERSION:4.0\nFN:Example\na.END:VC\n ARD\n"
        with self.assertRaises(ValueError):
            for record in split_vcard_file(card):
                validate_single_vcard(record)

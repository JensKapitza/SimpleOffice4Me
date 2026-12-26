import unittest

from app.vcard_utils import split_vcard_file, validate_single_vcard


class VcardFileSplitTests(unittest.TestCase):
    def test_file_bom_preserves_all_cards_and_embedded_unicode(self):
        first = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Example\r\nNOTE:a\ufeffb\r\nEND:VCARD\r\n"
        second = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Second\r\nEND:VCARD\r\n"
        for separator in ("\r\n", "\n", "\r"):
            with self.subTest(separator=repr(separator)):
                cards = split_vcard_file("\ufeff" + (first + second).replace("\r\n", separator))
                self.assertEqual([first, second], cards)
                self.assertEqual(["3.0", "4.0"], [validate_single_vcard(card)[1] for card in cards])

    def test_file_without_bom_is_unchanged(self):
        card = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Example\r\nEND:VCARD\r\n"
        self.assertEqual([card], split_vcard_file(card))

    def test_bom_does_not_allow_stray_or_incomplete_records(self):
        card = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Example\r\nEND:VCARD\r\n"
        for content in ("\ufeff\ufeff" + card, card + "\ufeff" + card, "\ufeffgarbage\n" + card,
                        "\ufeff" + card + "BEGIN:VCARD\n"):
            with self.subTest(content=repr(content)):
                with self.assertRaises(ValueError):
                    split_vcard_file(content)

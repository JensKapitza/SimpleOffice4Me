import unittest

from app.vcard_utils import split_vcard_file, validate_single_vcard


class VcardVersionOrderTests(unittest.TestCase):
    def test_vcard3_version_can_follow_properties_without_losing_them(self):
        properties = ["FN:Synthetic", "N:Example;Ada;;;", "NOTE:before", "X-EXAMPLE:after"]
        for position in range(len(properties) + 1):
            with self.subTest(position=position):
                card = "\r\n".join(["BEGIN:VCARD", *properties[:position], "VERSION:3.0",
                                     *properties[position:], "END:VCARD", ""])
                lines, version = validate_single_vcard(card)
                self.assertEqual("3.0", version)
                self.assertEqual(["BEGIN:VCARD", "VERSION:3.0", *properties, "END:VCARD"], lines)

    def test_mixed_version_file_preserves_each_card(self):
        first = "BEGIN:VCARD\r\nFN:First\r\nN:First;;;;\r\nVERSION:3.0\r\nEND:VCARD\r\n"
        second = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Second\r\nEND:VCARD\r\n"
        cards = split_vcard_file(first + second)
        self.assertEqual([first, second], cards)
        self.assertEqual(["3.0", "4.0"], [validate_single_vcard(card)[1] for card in cards])

    def test_vcard4_still_requires_version_first(self):
        card = "BEGIN:VCARD\r\nFN:Example\r\nVERSION:4.0\r\nEND:VCARD\r\n"
        with self.assertRaisesRegex(ValueError, "immediately"):
            validate_single_vcard(card)

    def test_invalid_legacy_envelopes_remain_rejected(self):
        for body in ("N:Example;;;;\nVERSION:3.0", "FN:Example\nVERSION:3.0\nVERSION:3.0",
                     "FN:Example\nVERSION:2.1", "FN:Example", "FN:Example\nBEGIN:VCARD\nVERSION:3.0"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                validate_single_vcard("BEGIN:VCARD\n" + body + "\nEND:VCARD\n")

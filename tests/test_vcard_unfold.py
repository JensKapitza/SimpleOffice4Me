import unittest

from app.vcard_utils import MAX_VCARD_BYTES, unfold_vcard_lines, validate_single_vcard


class VcardUnfoldTests(unittest.TestCase):
    def test_large_folded_property_preserves_every_character(self):
        fragment = "A" * 70 + "\u00e4"
        card = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Example\r\nX-DATA:" + fragment
        card += ("\r\n " + fragment) * 10_000 + "\r\nEND:VCARD\r\n"
        lines, version = validate_single_vcard(card)
        self.assertEqual("4.0", version)
        self.assertEqual("X-DATA:" + fragment * 10_001, lines[3])

    def test_removes_only_one_continuation_character(self):
        self.assertEqual(["NOTE:a b\tc"], unfold_vcard_lines("NOTE:a\r\n  b\r\n\t\tc\r\n"))

    def test_rejects_empty_or_orphan_continuation(self):
        for text in (" FN:Example", "\r\n FN:Example", "NOTE:a\r\n \r\nNOTE:b", "NOTE:a\r\n\t"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                unfold_vcard_lines(text)

    def test_size_limit_stays_in_force(self):
        with self.assertRaisesRegex(ValueError, "too large"):
            unfold_vcard_lines("a" * (MAX_VCARD_BYTES + 1))

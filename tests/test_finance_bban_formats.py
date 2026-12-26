"""Regression tests for national BBAN structure in duplicate detection."""
import re
import unittest

from app.finance_schema import _BBAN_FORMATS, _IBAN_LENGTHS, known_sender_iban


def _with_check_digits(country, bban):
    expanded = "".join(str(ord(c) - 55) if c.isalpha() else c for c in bban + country + "00")
    return f"{country}{98 - int(expanded) % 97:02d}{bban}"


class BbanTests(unittest.TestCase):
    def test_registered_bban_formats_cover_all_registered_lengths(self):
        self.assertEqual(set(_IBAN_LENGTHS), set(_BBAN_FORMATS))
        self.assertEqual(89, len(_BBAN_FORMATS))
        for country, pattern in _BBAN_FORMATS.items():
            with self.subTest(country=country):
                parts = re.findall(r"\[([^]]+)\]\{(\d+)\}", pattern.pattern)
                valid = "".join(("A" if kind == "A-Z" else "0") * int(size) for kind, size in parts)
                self.assertEqual(_IBAN_LENGTHS[country] - 4, len(valid))
                candidate = _with_check_digits(country, valid)
                self.assertEqual(candidate, known_sender_iban(candidate))
                offset = 0
                for kind, size in parts:
                    if kind != "0-9A-Z":
                        wrong = "0" if kind == "A-Z" else "A"
                        invalid = valid[:offset] + wrong + valid[offset + 1:]
                        self.assertEqual("", known_sender_iban(_with_check_digits(country, invalid)))
                    offset += int(size)

    def test_nl_be_fr_examples_and_recomputed_invalid_check_digits(self):
        for country, good, invalid in (
            ("NL", "ABCD0000000000", "0BCD0000000000"),
            ("BE", "000000000000", "A00000000000"),
            ("FR", "0000000000A000000000000", "A000000000A000000000000"),
        ):
            with self.subTest(country=country):
                candidate = _with_check_digits(country, good)
                self.assertEqual(candidate, known_sender_iban(candidate))
                self.assertEqual("", known_sender_iban(_with_check_digits(country, invalid)))

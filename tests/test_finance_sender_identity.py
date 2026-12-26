"""Focused checks for conservative sender identity in bank imports."""
import unittest

from app.finance_schema import known_sender_iban


class FinanceSenderIdentityTests(unittest.TestCase):
    def test_registered_lengths_and_numeric_check_digits(self):
        for value in ("DE36000000000000000000", "NL05ABCD0000000000"):
            with self.subTest(value=value):
                self.assertEqual(value, known_sender_iban(value.lower()))
        for value in (
            "ZZ66000000000000000000",
            "DE3600000000000000000",
            "DE360000000000000000000",
            "DEF7000000000000000000",
        ):
            with self.subTest(value=value):
                self.assertEqual("", known_sender_iban(value))

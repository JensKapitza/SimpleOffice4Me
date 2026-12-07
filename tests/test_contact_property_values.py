"""Regression coverage for supplementary vCard values with quoted parameters."""
import unittest

from app.contact_property_values import property_values, raw_property_value


class ContactPropertyValuesTests(unittest.TestCase):
    def test_quoted_parameter_colons_are_not_value_delimiters(self):
        self.assertEqual("shared@example.test", raw_property_value(
            'item1.EMAIL;X-LABEL="home:private";TYPE=WORK:shared@example.test'))
        self.assertEqual("tel:+49123456789", raw_property_value(
            'TEL;X-LABEL="desk:main":tel:+49123456789'))

    def test_unclosed_parameter_is_not_a_value(self):
        self.assertEqual("", raw_property_value('EMAIL;X-LABEL="work:shared@example.test'))
        self.assertEqual([], list(property_values(
            {"vcard_1": 'EMAIL;X-LABEL="work:shared@example.test'}, "email", "EMAIL")))

    def test_plain_and_escaped_values_remain_unchanged(self):
        self.assertEqual("a@example.test", raw_property_value("EMAIL:a@example.test"))
        self.assertEqual("a,b;c", raw_property_value(r"X-TEST:a\,b\;c"))
        self.assertEqual('"a:b"@example.test', raw_property_value('EMAIL:"a:b"@example.test'))

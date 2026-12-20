import unittest

from app.vcard_utils import property_signature


class VcardPropertySignatureTests(unittest.TestCase):
    def test_colon_inside_quoted_parameter_is_not_value_separator(self):
        first = 'X-CUSTOM;X-LABEL="team:one":old'
        second = 'X-CUSTOM;X-LABEL="team:two":new'
        self.assertNotEqual(property_signature(first), property_signature(second))
        self.assertEqual(property_signature(first), property_signature(first.replace(':old', ':changed')))

    def test_semicolons_inside_quoted_parameter_keep_order(self):
        first = 'X-CUSTOM;X-LABEL="A;B;C;D":old'
        second = 'X-CUSTOM;X-LABEL="A;C;B;D":new'
        self.assertNotEqual(property_signature(first), property_signature(second))

    def test_parameter_order_and_case_remain_normalized(self):
        first = 'item1.TEL;TYPE=HOME;X-LABEL="A;B:C":123'
        second = 'ITEM1.tel;x-label="a;b:c";type=home:456'
        self.assertEqual(property_signature(first), property_signature(second))
        self.assertNotEqual(property_signature(first), property_signature(second.replace('ITEM1', 'ITEM2')))

    def test_quotes_in_property_value_do_not_change_signature(self):
        self.assertEqual(property_signature('X-NOTE:some "text;with:punctuation"'), property_signature('X-NOTE:other'))

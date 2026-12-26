import unittest

from app.vcard_utils import property_name, split_vcard_file, validate_single_vcard


class VcardPropertyNameTests(unittest.TestCase):
    def test_invalid_identifiers_cannot_alias_valid_properties(self):
        for raw in ('.FN:Name', 'bad group.FN:Name', 'a.b.FN:Name',
                    'group_.EMAIL:example@example.invalid', 'x-\u017f:Value',
                    'group\u00e4.NOTE:Text', 'FN :Name', ':Empty name'):
            with self.subTest(raw=raw):
                self.assertEqual('', property_name(raw))

    def test_invalid_content_lines_rejected_during_shared_preflight(self):
        for version in ('3.0', '4.0'):
            for raw in ('.FN:Other', 'bad group.EMAIL:example@example.invalid',
                        'a.b.NOTE:Text', 'X-\u017f:Value', 'NOTE',
                        'NOTE;X-LABEL="a:b"', ':Empty name'):
                with self.subTest(version=version, raw=raw):
                    card = f'BEGIN:VCARD\r\nVERSION:{version}\r\nFN:Name\r\n{raw}\r\nEND:VCARD\r\n'
                    with self.assertRaisesRegex(ValueError, 'vCard property is malformed'):
                        validate_single_vcard(card)
                    with self.assertRaisesRegex(ValueError, 'vCard property is malformed'):
                        for record in split_vcard_file(card):
                            validate_single_vcard(record)

    def test_valid_names_and_quoted_parameters_keep_original_text(self):
        fields = ['Item-2.fN;LANGUAGE=de:Name', 'g1.X-LABEL;X-LABEL="a:b;c":Wert',
                  'NOTE:Text with : and "quotes"', 'X-EMPTY:']
        self.assertEqual(['FN', 'X-LABEL', 'NOTE', 'X-EMPTY'],
                         [property_name(line) for line in fields])
        for version in ('3.0', '4.0'):
            with self.subTest(version=version):
                card = '\r\n'.join(['BEGIN:VCARD', f'VERSION:{version}', *fields, 'END:VCARD'])
                lines, actual = validate_single_vcard(card)
                self.assertEqual(version, actual)
                self.assertEqual(fields, lines[2:-1])

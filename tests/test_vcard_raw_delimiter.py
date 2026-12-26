import tempfile
import unittest

from app.contact_store import ContactStore
from app.vcard_utils import unfold_vcard_lines, validate_single_vcard


class VcardRawDelimiterTests(unittest.TestCase):
    def test_colon_inside_parameter_is_not_a_value_delimiter(self):
        for raw in ('X-LABEL;LABEL="a:b"', 'X-LABEL;LABEL="a:b',
                    'item.X-LABEL;LABEL="https://example.invalid"'):
            with self.subTest(raw=raw):
                self.assertEqual('', ContactStore._safe_raw_vcard_line(raw))

    def test_valid_quoted_parameters_and_empty_values_are_preserved(self):
        for raw in ('X-LABEL;LABEL="a:b":value', 'X-LABEL;LABEL="a:b":',
                    'X-LABEL:value with "quotes" and : colons'):
            with self.subTest(raw=raw):
                self.assertEqual(raw, ContactStore._safe_raw_vcard_line(raw))

    def test_existing_structural_guards_remain(self):
        for raw in ('X-LABEL:ok\r\nFN:bad', 'FN:bad', 'BEGIN:VCARD', 'END:VCARD',
                    'item.BEGIN:VCARD', 'item.END;X-A=b:VCARD',
                    'X-LABEL:value\n BEGIN:VCARD'):
            with self.subTest(raw=raw):
                self.assertEqual('', ContactStore._safe_raw_vcard_line(raw))

    def test_literal_envelope_text_is_not_a_structural_property(self):
        for raw in ('X-LABEL:BEGIN:VCARD', 'item.NOTE:example end:vcard',
                    'X-LABEL;LABEL="BEGIN:VCARD":value', 'X-LABEL:END:VCARD'):
            with self.subTest(raw=raw):
                self.assertEqual(raw, ContactStore._safe_raw_vcard_line(raw))

    def test_literal_envelope_text_survives_file_import_and_reexport(self):
        properties = ('X-LABEL:BEGIN:VCARD', 'item.NOTE:example end:vcard',
                      'X-LABEL;LABEL="BEGIN:VCARD":value', 'X-LABEL:END:VCARD')
        for version in ('3.0', '4.0'):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
                card = '\r\n'.join(('BEGIN:VCARD', f'VERSION:{version}', 'FN:Synthetic',
                                    'NOTE:Primary', *properties, 'END:VCARD', ''))
                store = ContactStore(source)
                self.assertEqual(1, store.import_vcards(card, 'admin'))
                contact = store.contacts('admin')[0]
                self.assertTrue(set(properties).issubset(contact['fields'].values()))
                exported = store.vcard(contact['contact_id'], 'admin')
                self.assertTrue(set(properties).issubset(unfold_vcard_lines(exported)))
                restored = ContactStore(target)
                self.assertEqual(1, restored.import_vcards(exported, 'admin'))
                self.assertTrue(set(properties).issubset(restored.contacts('admin')[0]['fields'].values()))

    def test_import_rejects_disallowed_controls(self):
        for version in ('3.0', '4.0'):
            for char in ('\x00', '\x0b', '\x0c', '\x1f', '\x7f'):
                for raw in ('FN:a' + char + 'b', 'X-LABEL;X-A="a' + char + 'b":value',
                            'X-LABEL:a' + char + 'b'):
                    with self.subTest(version=version, raw=repr(raw)):
                        card = '\r\n'.join(('BEGIN:VCARD', 'VERSION:' + version, 'FN:Primary',
                                            raw, 'END:VCARD', ''))
                        with self.assertRaisesRegex(ValueError, 'control character'):
                            validate_single_vcard(card)

    def test_raw_export_rejects_disallowed_controls(self):
        for char in ('\x00', '\x0b', '\x0c', '\x1f', '\x7f', '\r', '\n'):
            with self.subTest(char=repr(char)):
                self.assertEqual('', ContactStore._safe_raw_vcard_line('X-LABEL:a' + char + 'b'))
                self.assertEqual('', ContactStore._safe_stored_raw_vcard_line('vcard_000_fn', 'FN:a' + char + 'b'))
        for raw in ('X-LABEL:tab\tvalue', 'X-LABEL:escaped\\nvalue', 'X-LABEL:café'):
            self.assertEqual(raw, ContactStore._safe_raw_vcard_line(raw))
            self.assertIn(raw, validate_single_vcard('\r\n'.join(
                ('BEGIN:VCARD', 'VERSION:4.0', 'FN:Primary', raw, 'END:VCARD', '')))[0])

    def test_dav_preserves_legacy_control_value_even_if_slot_reused(self):
        store = object.__new__(ContactStore)
        existing = {'vcard_000_fn': 'FN:a\x00b'}
        incoming = {'vcard_000_fn': 'FN:Valid'}
        merged = store._preserve_carddav_fields(incoming, existing, {'display_name'})
        self.assertEqual('FN:Valid', merged['vcard_000_fn'])
        self.assertIn('FN:a\x00b', merged.values())
        self.assertEqual(2, len(merged))

    def test_export_omits_malformed_legacy_raw_property(self):
        invalid = 'X-LABEL;LABEL="a:b"'
        valid = 'X-LABEL;LABEL="a:b":value'
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            contact = store.upsert({'display_name': 'Synthetic',
                                    'custom_vcard_000_x-label': invalid,
                                    'custom_vcard_001_x-label': valid}, 'admin')
            exported = store.vcard(contact['contact_id'], 'admin')
            self.assertNotIn(invalid, unfold_vcard_lines(exported))
            self.assertIn(valid, unfold_vcard_lines(exported))
            self.assertIn(invalid, store.get(contact['contact_id'], 'admin')['fields'].values())
            self.assertEqual(1, ContactStore(target).import_vcards(exported, 'admin'))

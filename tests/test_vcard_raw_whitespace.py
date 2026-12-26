import tempfile
import unittest

from app.contact_store import ContactStore


class VcardRawWhitespaceTests(unittest.TestCase):
    def test_raw_validation_preserves_trailing_whitespace(self):
        for raw in ('X-CUSTOM:  value \t ', 'TEL;TYPE=work:+123  ', 'X-EMPTY:   '):
            with self.subTest(raw=raw):
                self.assertEqual(raw, ContactStore._safe_raw_vcard_line(raw))
        self.assertEqual('', ContactStore._safe_raw_vcard_line('X-CUSTOM:ok\r\nFN:bad'))
        self.assertEqual('', ContactStore._safe_raw_vcard_line('FN:bad'))

    def test_normalization_preserves_raw_but_not_ordinary_field_whitespace(self):
        raw = 'X-CUSTOM:  value \t '
        values = {'display_name': ' Name ', 'custom_vcard_000_x-custom': raw,
                  'custom_vcard_uid': ' uid ', 'custom_other': ' other '}
        fields = ContactStore._normalize(values, {'aliases': {'display_name': []}})
        self.assertEqual({'display_name': 'Name', 'vcard_000_x-custom': raw,
                          'vcard_uid': 'uid', 'other': 'other'}, fields)

    def test_import_export_patch_and_reimport_preserve_raw_whitespace(self):
        raw = 'X-CUSTOM:  value \t '
        card = 'BEGIN:VCARD\r\nVERSION:4.0\r\nUID:whitespace\r\nFN:Synthetic\r\n' + raw + '\r\nEND:VCARD\r\n'
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card, 'admin'))
            contact = store.contacts('admin')[0]
            self.assertIn(raw, contact['fields'].values())
            key = next(key for key, value in contact['fields'].items() if value == raw)
            changed_raw = 'X-CUSTOM:changed  '
            store.patch_fields(contact['contact_id'], {key: changed_raw}, 'admin')
            store.patch_fields(contact['contact_id'], {'display_name': 'Updated'}, 'admin')
            exported = store.export_vcards('admin')
            self.assertIn(changed_raw + '\r\n', exported)
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, 'admin'))
            self.assertIn(changed_raw, restored.contacts('admin')[0]['fields'].values())

    def test_oversized_raw_whitespace_rejected_before_write(self):
        raw = 'X-CUSTOM:' + ' ' * 4000
        card = 'BEGIN:VCARD\r\nVERSION:4.0\r\nUID:oversized\r\nFN:Synthetic\r\n' + raw + '\r\nEND:VCARD\r\n'
        with tempfile.TemporaryDirectory() as directory:
            store = ContactStore(directory)
            with self.assertRaisesRegex(ValueError, 'cannot be preserved without loss'):
                store.import_vcards(card, 'admin')
            self.assertEqual([], store.contacts('admin'))

import tempfile
import unittest

from app.contact_store import ContactStore
from app.vcard_utils import unfold_vcard_lines


class VcardLegacyRawPreservationTests(unittest.TestCase):
    def test_invalid_legacy_values_are_not_exportable(self):
        for raw in ('X-CUSTOM:' + 'a' * 4000, 'X-CUSTOM;X-LABEL="team:one"',
                    'FN:Legacy', 'BEGIN:VCARD', 'X-TEST:bad\x01'):
            with self.subTest(raw=raw[:40]):
                self.assertEqual('', ContactStore._safe_stored_raw_vcard_line('vcard_000_x-test', raw))
        self.assertEqual('X-CUSTOM:valid ', ContactStore._safe_stored_raw_vcard_line(
            'vcard_000_x-test', 'X-CUSTOM:valid '))
        self.assertEqual('FN:Additional', ContactStore._safe_stored_raw_vcard_line(
            'vcard_001_fn', 'FN:Additional'))

    def test_hidden_values_survive_dav_omission(self):
        store = object.__new__(ContactStore)
        existing = {
            'vcard_000_x-custom': 'X-CUSTOM;X-LABEL="team:one"',
            'vcard_001_x-custom': 'X-CUSTOM:' + 'a' * 4000,
            'vcard_002_fn_bad': 'FN:Legacy',
            'vcard_003_x-custom': 'X-CUSTOM:bad\x01',
            'vcard_004_tel': 'TEL:123',
        }
        merged = store._preserve_carddav_fields(
            {'display_name': 'Changed'}, existing, {'display_name', 'unknown_properties', 'phone'})
        self.assertEqual(
            {**{k: v for k, v in existing.items() if k != 'vcard_004_tel'}, 'display_name': 'Changed'},
            merged)

    def test_collision_does_not_make_legacy_name_visible(self):
        store = object.__new__(ContactStore)
        incoming = {'vcard_000_x-custom': 'X-CUSTOM:new'}
        existing = {'vcard_000_x-custom': 'FN:Legacy'}
        released = {'display_name', 'unknown_properties'}
        merged = store._preserve_carddav_fields(incoming, existing, released)
        self.assertEqual({'FN:Legacy', 'X-CUSTOM:new'}, set(merged.values()))
        key = next(k for k, v in merged.items() if v == 'FN:Legacy')
        self.assertEqual('', store._safe_stored_raw_vcard_line(key, merged[key]))
        self.assertEqual(merged, store._preserve_carddav_fields(incoming, merged, released))

    def test_legacy_fields_survive_store_dav_roundtrip_without_export(self):
        invalid = 'X-CUSTOM;X-LABEL="team:one"'
        oversized = 'X-OVERSIZED:' + 'a' * 4000
        card = ('BEGIN:VCARD\r\nVERSION:4.0\r\nUID:legacy\r\nFN:Updated\r\n'
                'X-CUSTOM:new\r\nEND:VCARD\r\n')
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            store.upsert({'display_name': 'Original', 'custom_vcard_000_x-custom': invalid,
                          'custom_vcard_001_x-oversized': oversized}, 'admin', 'legacy')
            changed = store.conditional_upsert_vcard(card, 'carddav:admin', 'legacy')
            self.assertTrue({invalid, oversized, 'X-CUSTOM:new'}.issubset(changed['fields'].values()))
            exported = unfold_vcard_lines(store.vcard('legacy', 'admin'))
            self.assertNotIn(invalid, exported)
            self.assertFalse(any(line.startswith('X-OVERSIZED:') for line in exported))
            self.assertIn('X-CUSTOM:new', exported)
            repeated = store.conditional_upsert_vcard(card, 'carddav:admin', 'legacy')
            self.assertEqual(changed['fields'], repeated['fields'])

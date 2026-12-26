from collections import Counter
import tempfile
import unittest

from app.contact_store import ContactStore


class VcardRawMatchingTests(unittest.TestCase):
    def test_exact_value_takes_priority_over_same_signature(self):
        store = object.__new__(ContactStore)
        first = 'X-CUSTOM;X-LABEL="same":first'
        second = 'X-CUSTOM;X-LABEL="same":second'
        for values in ((first, second), (second, first)):
            existing = {f"vcard_{i:03d}_x-custom": value for i, value in enumerate(values)}
            incoming = {"vcard_000_x-custom": second}
            with self.subTest(values=values):
                merged = store._preserve_carddav_fields(incoming, existing, {"unknown_properties"})
                self.assertEqual(Counter((first, second)), Counter(merged.values()))

    def test_exact_matches_consume_only_one_occurrence(self):
        store = object.__new__(ContactStore)
        first, second = "X-CUSTOM:first", "X-CUSTOM:second"
        existing = {"vcard_000_x-custom": first, "vcard_001_x-custom": first,
                    "vcard_002_x-custom": second}
        incoming = {"vcard_000_x-custom": second, "vcard_001_x-custom": first}
        merged = store._preserve_carddav_fields(incoming, existing, {"unknown_properties"})
        self.assertEqual(Counter((first, first, second)), Counter(merged.values()))

    def test_replacement_and_released_standard_deletion_remain_supported(self):
        store = object.__new__(ContactStore)
        for prop, released, expected in (
            ("X-CUSTOM", {"unknown_properties"}, ["X-CUSTOM:second", "X-CUSTOM:new"]),
            ("TEL", {"phone"}, ["TEL:second"]),
            ("TEL", set(), ["TEL:first", "TEL:second"]),
        ):
            with self.subTest(prop=prop, released=released):
                existing = {"vcard_000_raw": f"{prop}:first", "vcard_001_raw": f"{prop}:second"}
                incoming = {"vcard_000_raw": f"{prop}:second"}
                if prop == "X-CUSTOM":
                    incoming["vcard_001_raw"] = f"{prop}:new"
                merged = store._preserve_carddav_fields(incoming, existing, released)
                self.assertEqual(Counter(expected), Counter(merged.values()))

    def test_store_preserves_omitted_unknown_value_after_reordered_dav_put(self):
        prefix = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:raw-match\r\nFN:Synthetic\r\n"
        suffix = "END:VCARD\r\n"
        first, second = "X-CUSTOM:first", "X-CUSTOM:second"
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            store.upsert_vcard(prefix + first + "\r\n" + second + "\r\n" + suffix, "admin")
            updated = store.conditional_upsert_vcard(prefix + second + "\r\n" + suffix, "carddav:admin", "raw-match")
            self.assertEqual(Counter((first, second)), Counter(
                value for key, value in updated["fields"].items() if key.endswith("_x-custom")
            ))

    def test_store_preserves_ambiguous_unknown_values_and_replay_is_idempotent(self):
        prefix = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:ambiguous-match\r\nFN:Synthetic\r\n"
        suffix = "END:VCARD\r\n"
        first, second, new = "X-CUSTOM:first", "X-CUSTOM:second", "X-CUSTOM:new"
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            store.upsert_vcard(prefix + first + "\r\n" + second + "\r\n" + suffix, "admin")
            for _ in range(2):
                updated = store.conditional_upsert_vcard(
                    prefix + new + "\r\n" + suffix, "carddav:admin", "ambiguous-match")
                self.assertEqual(Counter((first, second, new)), Counter(
                    value for key, value in updated["fields"].items() if key.endswith("_x-custom")
                ))

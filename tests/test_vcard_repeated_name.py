import tempfile
import unittest
from unittest.mock import patch

from app.contact_store import ContactStore, VCARD_EXPORT_CONFIG_KEY, VCARD_EXPORT_FIELDS
from app.vcard_utils import property_name, unfold_vcard_lines


SECONDARY = 'item2.FN;LANGUAGE=en;X-LABEL="a:b;c":Secondary'


def card(*properties, version="4.0"):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Primary", *properties, "END:VCARD", ""))


def names(content):
    return [line for line in unfold_vcard_lines(content) if property_name(line) == "FN"]


class VcardRepeatedNameTests(unittest.TestCase):
    def test_additional_name_requires_typed_slot(self):
        raw = 'item2.FN;LANGUAGE=en;X-LABEL="a:b;c":Secondary  '
        for key in ('vcard_000_fn', 'vcard_preserved_001_fn', 'vcard_1000_fn'):
            self.assertEqual(raw, ContactStore._safe_stored_raw_vcard_line(key, raw))
        for key in ('vcard_000_x-label', 'vcard_uid', 'vcard_fn', 'vcard_000_fn_other'):
            self.assertEqual('', ContactStore._safe_stored_raw_vcard_line(key, raw))
        self.assertEqual(raw, ContactStore._safe_raw_vcard_line(raw, allow_additional_name=True))
        for bad in ('FN;LABEL="a:b"', 'FN:ok\r\nUID:bad', 'item.BEGIN:VCARD', 'UID:bad'):
            self.assertEqual('', ContactStore._safe_stored_raw_vcard_line('vcard_000_fn', bad))
        self.assertEqual('FN:BEGIN:VCARD', ContactStore._safe_stored_raw_vcard_line('vcard_000_fn', 'FN:BEGIN:VCARD'))
        self.assertEqual('', ContactStore._safe_stored_raw_vcard_line('vcard_000_x-label', 'FN:BEGIN:VCARD'))
        self.assertEqual('X-LABEL:valid', ContactStore._safe_stored_raw_vcard_line('vcard_000_x-label', 'X-LABEL:valid'))

    def test_parser_keeps_first_and_preserves_additional_names(self):
        for version in ("3.0", "4.0"):
            with self.subTest(version=version):
                values, _, _ = ContactStore._vcard_values(card(SECONDARY, "FN:Third", version=version))
                self.assertEqual("Primary", values["display_name"])
                self.assertEqual(SECONDARY, values["custom_vcard_000_fn"])
                self.assertEqual("FN:Third", values["custom_vcard_001_fn"])

    def test_oversized_additional_name_fails(self):
        with self.assertRaisesRegex(ValueError, "cannot be preserved"):
            ContactStore._vcard_values(card("FN:" + "x" * 4000))

    def test_export_uses_display_name_release_and_single_placeholder(self):
        store = object.__new__(ContactStore)
        contact = {"contact_id": "synthetic", "fields": {
            "display_name": "Primary", "vcard_000_fn": SECONDARY, "vcard_001_fn": "FN:Third",
            "vcard_002_x-label": "FN:Unexpected",
        }}
        with patch.object(store, "get", return_value=contact), patch.object(
            store, "vcard_export_fields", side_effect=lambda: set(VCARD_EXPORT_FIELDS)
        ):
            self.assertEqual(["FN:Primary", SECONDARY, "FN:Third"],
                             names(store.vcard("synthetic", "admin", {"display_name"})))
            self.assertEqual(["FN:"], names(store.vcard("synthetic", "admin", {"unknown_properties"})))
            self.assertEqual(["FN:"], names(store.vcard("synthetic", "admin", set())))

    def test_dav_omission_preserves_hidden_additional_names(self):
        store = object.__new__(ContactStore)
        existing = {"display_name": "Primary", "vcard_000_fn": SECONDARY}
        incoming = {"display_name": "Primary"}
        self.assertEqual(existing, store._preserve_carddav_fields(incoming, existing, {"unknown_properties"}))
        self.assertEqual(incoming, store._preserve_carddav_fields(incoming, existing, {"display_name"}))

    def test_store_roundtrip_and_private_export(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card(SECONDARY, "FN:Third", "FN:BEGIN:VCARD"), "admin"))
            contact = store.contacts("admin")[0]
            cid = contact["contact_id"]
            exported = store.vcard(cid, "admin")
            self.assertEqual(["FN:Primary", SECONDARY, "FN:Third", "FN:BEGIN:VCARD"], names(exported))
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, "admin"))
            self.assertEqual("Primary", restored.get(cid, "admin")["fields"]["display_name"])
            self.assertIn(SECONDARY, restored.get(cid, "admin")["fields"].values())
            self.assertIn("FN:Third", restored.get(cid, "admin")["fields"].values())
            self.assertIn("FN:BEGIN:VCARD", restored.get(cid, "admin")["fields"].values())
            schema = store.schema()
            aliases = dict(schema["aliases"])
            aliases[VCARD_EXPORT_CONFIG_KEY] = ["unknown_properties"]
            store.save_schema(schema["required"], aliases, "admin")
            self.assertEqual(["FN:"], names(store.vcard(cid, "admin")))
            self.assertEqual(contact["fields"], store.get(cid, "admin")["fields"])

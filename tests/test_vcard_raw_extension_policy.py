import tempfile
import unittest
from unittest.mock import Mock

from app.contact_store import ContactStore, VCARD_EXPORT_CONFIG_KEY, VCARD_EXTENSION_FIELDS


class VcardRawExtensionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.store = object.__new__(ContactStore)
        self.raw = {
            field: f"item1.{name.lower()};X-LABEL=synthetic:fixture"
            for name, field in VCARD_EXTENSION_FIELDS.items()
        }
        self.fields = {"display_name": "Synthetic", "vcard_unknown": "X-EXAMPLE:visible"}
        self.fields.update({f"vcard_{field}": raw for field, raw in self.raw.items()})
        self.store.get = Mock(return_value={"contact_id": "fixture", "fields": self.fields})
        self.store.vcard_export_fields = Mock()

    def test_unknown_release_does_not_release_known_extensions(self):
        self.store.vcard_export_fields.return_value = {"display_name", "unknown_properties"}
        exported = self.store.vcard("fixture", "admin")
        self.assertIn("X-EXAMPLE:visible", exported)
        for raw in self.raw.values():
            with self.subTest(raw=raw):
                self.assertNotIn(raw, exported)
        self.assertEqual(len(self.raw) + 2, len(self.fields))

    def test_each_specific_release_works_without_unknown_release(self):
        for field, raw in self.raw.items():
            with self.subTest(field=field):
                self.store.vcard_export_fields.return_value = {"display_name", field}
                exported = self.store.vcard("fixture", "admin")
                self.assertIn(raw, exported)
                self.assertNotIn("X-EXAMPLE:visible", exported)
                for other in self.raw.values():
                    if other != raw:
                        self.assertNotIn(other, exported)

    def test_request_selection_only_narrows_schema_release(self):
        self.store.vcard_export_fields.return_value = {"display_name", "unknown_properties", "bank_bic"}
        exported = self.store.vcard("fixture", "admin", {"unknown_properties", "bank_iban"})
        self.assertIn("X-EXAMPLE:visible", exported)
        self.assertNotIn(self.raw["bank_iban"], exported)
        self.assertNotIn(self.raw["bank_bic"], exported)

    def test_stored_raw_extension_is_not_modified_by_export(self):
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            raw = self.raw["bank_iban"]
            contact = store.upsert({"display_name": "Synthetic", "custom_vcard_000": raw}, "admin")
            schema = store.schema()
            aliases = dict(schema["aliases"])
            aliases[VCARD_EXPORT_CONFIG_KEY] = ["display_name", "unknown_properties"]
            store.save_schema(schema["required"], aliases, "admin")
            self.assertNotIn(raw, store.vcard(contact["contact_id"], "admin"))
            self.assertEqual(raw, store.get(contact["contact_id"], "admin")["fields"]["vcard_000"])
            aliases[VCARD_EXPORT_CONFIG_KEY] = ["display_name", "bank_iban"]
            store.save_schema(schema["required"], aliases, "admin")
            self.assertIn(raw, store.vcard(contact["contact_id"], "admin"))

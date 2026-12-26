import tempfile
import unittest

from app.contact_store import ContactStore, VCARD_EXPORT_CONFIG_KEY, VCARD_EXPORT_FIELDS
from app.vcard_utils import unfold_vcard_lines


PROPERTIES = (("NICKNAME", "nickname"), ("TITLE", "title"), ("ROLE", "role"), ("NOTE", "note"))


def card(*properties, version="4.0"):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Synthetic",
                       *properties, "END:VCARD", ""))


def secondary(name):
    return f'item2.{name};LANGUAGE=en;X-LABEL="a:b;c":Secondary'


class VcardRepeatedTextTests(unittest.TestCase):
    def test_parser_keeps_first_and_retains_extra(self):
        for version in ("3.0", "4.0"):
            for name, field in PROPERTIES:
                with self.subTest(version=version, field=field):
                    values, _, _ = ContactStore._vcard_values(
                        card(f"{name}:Primary", secondary(name), version=version)
                    )
                    self.assertEqual("Primary", values[field])
                    self.assertEqual(secondary(name), values[f"custom_vcard_000_{name.lower()}"])

    def test_oversized_additional_values_fail(self):
        for name, field in PROPERTIES:
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, "cannot be preserved"):
                    ContactStore._vcard_values(card(f"{name}:Primary", name + ":" + "x" * 4000))

    def test_dav_policy_preserves_hidden_and_removes_released_values(self):
        store = object.__new__(ContactStore)
        for name, field in PROPERTIES:
            with self.subTest(field=field):
                existing = {field: "Primary", f"vcard_000_{name.lower()}": secondary(name)}
                self.assertEqual(existing, store._preserve_carddav_fields({}, existing, {"unknown_properties"}))
                self.assertEqual({}, store._preserve_carddav_fields({}, existing, {field}))

    def test_store_roundtrip_and_export_policy(self):
        properties = [line for name, _ in PROPERTIES for line in (f"{name}:Primary", secondary(name))]
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card(*properties), "admin"))
            contact = store.contacts("admin")[0]
            cid = contact["contact_id"]
            exported = store.vcard(cid, "admin")
            self.assertTrue(set(properties).issubset(unfold_vcard_lines(exported)))
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, "admin"))
            original_fields = contact["fields"]
            actual_fields = restored.get(cid, "admin")["fields"]
            for name, field in PROPERTIES:
                self.assertEqual(original_fields[field], actual_fields[field])
                self.assertIn(secondary(name), actual_fields.values())
            schema = store.schema()
            aliases = dict(schema["aliases"])
            aliases[VCARD_EXPORT_CONFIG_KEY] = [field for field in VCARD_EXPORT_FIELDS if field != "unknown_properties"]
            store.save_schema(schema["required"], aliases, "admin")
            self.assertTrue(set(properties).issubset(unfold_vcard_lines(store.vcard(cid, "admin"))))
            for name, field in PROPERTIES:
                aliases[VCARD_EXPORT_CONFIG_KEY] = [key for key in VCARD_EXPORT_FIELDS if key != field]
                store.save_schema(schema["required"], aliases, "admin")
                reduced = store.vcard(cid, "admin")
                self.assertNotIn(secondary(name), unfold_vcard_lines(reduced))
                self.assertNotIn(f"{name}:Primary", unfold_vcard_lines(reduced))
                updated = store.conditional_upsert_vcard(reduced, "carddav:admin", cid)
                self.assertEqual("Primary", updated["fields"][field])
                self.assertIn(secondary(name), updated["fields"].values())

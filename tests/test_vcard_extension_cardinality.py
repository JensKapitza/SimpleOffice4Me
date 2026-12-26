import tempfile
import unittest

from app.contact_store import ContactStore, VCARD_EXTENSION_FIELDS


def card(version, *properties):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Synthetic", *properties, "END:VCARD", ""))


class VcardExtensionCardinalityTests(unittest.TestCase):
    def test_duplicate_scalar_extensions_are_rejected(self):
        for version in ("3.0", "4.0"):
            for name in VCARD_EXTENSION_FIELDS:
                for duplicate in (
                    f"{name}:first",
                    f"item1.{name.lower()};X-LABEL=synthetic:second",
                    f"{name}:",
                    f"{name}:\r\n second",
                ):
                    with self.subTest(version=version, name=name, duplicate=duplicate):
                        with self.assertRaisesRegex(ValueError, "repeated scalar vCard extension"):
                            ContactStore._vcard_values(card(version, f"{name}:first", duplicate))

    def test_distinct_extensions_and_repeated_multivalue_fields(self):
        for version in ("3.0", "4.0"):
            with self.subTest(version=version):
                properties = [f"{name}:" for name in VCARD_EXTENSION_FIELDS]
                values, _, metadata = ContactStore._vcard_values(card(
                    version, *properties, "EMAIL:", "EMAIL:second@example.invalid",
                    "TEL:", "TEL:123", "X-SIMPLEOFFICE-GROUP:one", "X-SIMPLEOFFICE-GROUP:two",
                ))
                self.assertTrue(all(values[f"custom_{key}"] == "" for key in VCARD_EXTENSION_FIELDS.values()))
                self.assertEqual("", values["email"])
                self.assertEqual("", values["phone"])
                self.assertIn("EMAIL:second@example.invalid", values.values())
                self.assertIn("TEL:123", values.values())
                self.assertEqual(["one", "two"], metadata["groups"])

    def test_file_import_rejects_repeated_extension_before_any_write(self):
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            prop = "X-SIMPLEOFFICE-BANK-IBAN"
            store.import_vcards(card("4.0", "UID:existing", f"{prop}:synthetic-original"), "admin")
            before = store.contacts("admin")
            with self.assertRaisesRegex(ValueError, "repeated scalar vCard extension"):
                store.import_vcards(
                    card("4.0", "UID:new", f"{prop}:synthetic-new")
                    + card("4.0", "UID:existing", f"{prop}:", f"{prop}:synthetic-other"),
                    "admin",
                )
            self.assertEqual(before, store.contacts("admin"))

    def test_dav_rejects_repeated_extension_without_changing_contact(self):
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            prop = "X-SIMPLEOFFICE-BANK-IBAN"
            original = store.upsert_vcard(card("4.0", f"{prop}:synthetic-original"), "admin")
            contact_id = original["contact_id"]
            before = store.get(contact_id, "admin")
            with self.assertRaisesRegex(ValueError, "repeated scalar vCard extension"):
                store.conditional_upsert_vcard(
                    card("4.0", f"{prop}:synthetic-first", f"{prop}:synthetic-second"),
                    "carddav:admin", contact_id,
                )
            self.assertEqual(before, store.get(contact_id, "admin"))

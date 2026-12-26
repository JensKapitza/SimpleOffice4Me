import tempfile
import unittest

from app.contact_store import ContactStore, VCARD_EXPORT_CONFIG_KEY, VCARD_EXPORT_FIELDS
from app.vcard_utils import unfold_vcard_lines


PRIMARY = "https://example.invalid/main"
SECONDARY = 'item2.URL;TYPE=WORK:https://example.invalid/work'
THIRD = 'URL;TYPE=HOME:https://example.invalid/home'


def card(*properties, version="4.0"):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "UID:url-test",
                       "FN:Synthetic", *properties, "END:VCARD", ""))


class VcardRepeatedUrlTests(unittest.TestCase):
    def test_parser_retains_additional_urls(self):
        for version in ("3.0", "4.0"):
            with self.subTest(version=version):
                values, _, _ = ContactStore._vcard_values(
                    card(f"URL:{PRIMARY}", SECONDARY, THIRD, version=version)
                )
                self.assertEqual(PRIMARY, values["website"])
                self.assertEqual(SECONDARY, values["custom_vcard_000_url"])
                self.assertEqual(THIRD, values["custom_vcard_001_url"])

    def test_overlong_additional_url_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "cannot be preserved"):
            ContactStore._vcard_values(card(f"URL:{PRIMARY}", "URL:" + "x" * 4000))

    def test_dav_policy_is_website_not_unknown_properties(self):
        store = object.__new__(ContactStore)
        existing = {"website": PRIMARY, "vcard_000_url": SECONDARY}
        self.assertEqual(existing, store._preserve_carddav_fields({}, existing, {"unknown_properties"}))
        self.assertEqual({}, store._preserve_carddav_fields({}, existing, {"website"}))

    def test_store_roundtrip_and_hidden_website_policy(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card(f"URL:{PRIMARY}", SECONDARY, THIRD), "admin"))
            contact = store.get("url-test", "admin")
            self.assertEqual(PRIMARY, contact["fields"]["website"])
            exported = store.vcard("url-test", "admin")
            self.assertTrue({f"URL:{PRIMARY}", SECONDARY, THIRD}.issubset(unfold_vcard_lines(exported)))
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, "admin"))
            self.assertEqual(contact["fields"], restored.get("url-test", "admin")["fields"])

            schema = store.schema()
            aliases = dict(schema["aliases"])
            aliases[VCARD_EXPORT_CONFIG_KEY] = [field for field in VCARD_EXPORT_FIELDS if field != "unknown_properties"]
            store.save_schema(schema["required"], aliases, "admin")
            self.assertIn(SECONDARY, unfold_vcard_lines(store.vcard("url-test", "admin")))

            aliases[VCARD_EXPORT_CONFIG_KEY] = [field for field in VCARD_EXPORT_FIELDS if field != "website"]
            store.save_schema(schema["required"], aliases, "admin")
            reduced = store.vcard("url-test", "admin")
            self.assertNotIn("URL", reduced)
            updated = store.conditional_upsert_vcard(reduced, "carddav:admin", "url-test")
            self.assertEqual(contact["fields"], updated["fields"])

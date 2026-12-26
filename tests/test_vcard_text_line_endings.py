import tempfile
import unittest

from app.contact_store import ContactStore
from app.vcard_utils import unfold_vcard_lines


class VcardTextLineEndingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = ContactStore(self.temp.name)
        self.contact_id = self.store.upsert({"display_name": "Synthetic"}, "admin")["contact_id"]

    def export_lines(self, selected=None):
        exported = self.store.vcard(self.contact_id, "admin", selected)
        payload = exported.replace("\r\n", "")
        self.assertNotIn("\r", payload)
        self.assertNotIn("\n", payload)
        return unfold_vcard_lines(exported)

    def test_canonical_text_line_endings_roundtrip_without_storage_changes(self):
        for separator in ("\r", "\r\n", "\n"):
            with self.subTest(separator=repr(separator)):
                original = "first" + separator + "second"
                self.store.patch_fields(self.contact_id, {"note": original}, "admin")
                self.assertIn(r"NOTE:first\nsecond", self.export_lines())
                self.assertEqual(original, self.store.get(self.contact_id, "admin")["fields"]["note"])
                with tempfile.TemporaryDirectory() as restored:
                    target = ContactStore(restored)
                    contact = target.upsert_vcard(self.store.vcard(self.contact_id, "admin"), "admin")
                    self.assertEqual("first\nsecond", contact["fields"]["note"])

    def test_structured_and_plain_address_line_endings(self):
        plain = "first\r\nsecond"
        structured = "third\rfourth"
        self.store.add_address(self.contact_id, "home", plain, "admin")
        self.store.add_address(self.contact_id, "work", "", "admin", {"street": structured})
        lines = self.export_lines()
        self.assertIn(r"ADR;TYPE=home:;;first\nsecond;;;;", lines)
        self.assertIn(r"ADR;TYPE=work:;;third\nfourth;;;;", lines)
        addresses = self.store.get(self.contact_id, "admin")["addresses"]
        self.assertEqual(plain, addresses[0]["value"])
        self.assertEqual(structured, addresses[1]["components"]["street"])

    def test_extension_text_and_selected_field_policy(self):
        self.store.patch_fields(self.contact_id, {
            "payment_terms": "first\rsecond", "email": "hidden@example.invalid",
        }, "admin")
        lines = self.export_lines({"display_name", "payment_terms"})
        self.assertIn(r"X-SIMPLEOFFICE-PAYMENT-TERMS:first\nsecond", lines)
        self.assertFalse(any(line.startswith("EMAIL:") for line in lines))
        self.assertEqual("first\rsecond", self.store.get(self.contact_id, "admin")["fields"]["payment_terms"])

    def test_existing_escapes_and_utf8_folding(self):
        note = "\u00e4" * 50 + ",;\\\nlast"
        self.store.patch_fields(self.contact_id, {"note": note}, "admin")
        self.assertIn("NOTE:" + "\u00e4" * 50 + r"\,\;\\\nlast", self.export_lines())

    def test_property_like_note_lines_stay_text(self):
        for separator in ("\r", "\r\n", "\n"):
            with self.subTest(separator=repr(separator)):
                original = separator.join(("first", "EMAIL:synthetic@example.invalid", "END:VCARD"))
                self.store.patch_fields(self.contact_id, {"note": original}, "admin")
                lines = self.export_lines({"display_name", "note"})
                self.assertIn(r"NOTE:first\nEMAIL:synthetic@example.invalid\nEND:VCARD", lines)
                self.assertEqual(lines.count("END:VCARD"), 1)
                self.assertFalse(any(line.startswith("EMAIL:") for line in lines))
                self.assertEqual(original, self.store.get(self.contact_id, "admin")["fields"]["note"])


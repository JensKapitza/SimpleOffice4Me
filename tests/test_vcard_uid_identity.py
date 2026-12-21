import tempfile
import unittest

from app.contact_store import ContactStore
from app.vcard_utils import unfold_vcard_lines


class VcardUidIdentityTests(unittest.TestCase):
    def test_uid_is_not_a_raw_property(self):
        for uid in ("urn:uuid:synthetic", "PHOTO:synthetic", "NOTE:synthetic"):
            with self.subTest(uid=uid):
                self.assertEqual("", ContactStore._safe_stored_raw_vcard_line("vcard_uid", uid))
        self.assertEqual("NOTE:synthetic", ContactStore._safe_stored_raw_vcard_line(
            "vcard_001_note", "NOTE:synthetic"))

    def test_photo_detection_ignores_uid(self):
        store = object.__new__(ContactStore)
        fields = {"vcard_uid": "PHOTO:synthetic"}
        self.assertFalse(store.has_photo({"fields": fields}))
        fields["vcard_001_photo"] = "PHOTO;ENCODING=B:abc"
        self.assertTrue(store.has_photo({"fields": fields}))

    def test_dav_keeps_identity_when_omitted(self):
        store = object.__new__(ContactStore)
        for uid in ("simple-id", "urn:uuid:synthetic", "NOTE:synthetic"):
            with self.subTest(uid=uid):
                self.assertEqual(
                    {"display_name": "New", "vcard_uid": uid},
                    store._preserve_carddav_fields(
                        {"display_name": "New"}, {"vcard_uid": uid},
                        {"display_name", "note", "unknown_properties"}))

    def test_dav_does_not_duplicate_old_identity(self):
        store = object.__new__(ContactStore)
        incoming = {"display_name": "New", "vcard_uid": "new-id"}
        self.assertEqual(incoming, store._preserve_carddav_fields(
            incoming, {"vcard_uid": "NOTE:synthetic"}, {"display_name"}))

    def test_file_roundtrip_does_not_export_uid_as_property(self):
        for uid in ("urn:uuid:synthetic", "NOTE:synthetic", "PHOTO:synthetic"):
            with self.subTest(uid=uid), tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
                store = ContactStore(source)
                card = f"BEGIN:VCARD\r\nVERSION:4.0\r\nUID:{uid}\r\nFN:Example\r\nEND:VCARD\r\n"
                self.assertEqual(1, store.import_vcards(card, "admin"))
                contact = store.contacts("admin")[0]
                exported = store.vcard(contact["contact_id"], "admin")
                self.assertEqual(1, unfold_vcard_lines(exported).count(f"UID:{uid}"))
                self.assertNotIn(uid, unfold_vcard_lines(exported))
                self.assertFalse(store.has_photo(contact))
                with self.assertRaisesRegex(ValueError, "contact has no embedded photo"):
                    store.photo(contact["contact_id"], "admin")
                restored = ContactStore(target)
                self.assertEqual(1, restored.import_vcards(exported, "admin"))
                copy = restored.contacts("admin")[0]
                self.assertEqual(contact["contact_id"], copy["contact_id"])
                self.assertEqual(uid, copy["fields"]["vcard_uid"])
                self.assertEqual(contact["fields"], copy["fields"])

    def test_dav_store_identity_omission_and_explicit_replacement(self):
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            card = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Example\r\n"
            contact = store.upsert_vcard(card + "UID:NOTE:synthetic\r\nEND:VCARD\r\n", "admin")
            contact_id = contact["contact_id"]
            kept = store.conditional_upsert_vcard(card + "END:VCARD\r\n", "carddav:admin", contact_id)
            self.assertEqual("NOTE:synthetic", kept["fields"]["vcard_uid"])
            changed = store.conditional_upsert_vcard(
                card + "UID:new-id\r\nEND:VCARD\r\n", "carddav:admin", contact_id)
            self.assertEqual("new-id", changed["fields"]["vcard_uid"])
            self.assertNotIn("NOTE:synthetic", changed["fields"].values())
            self.assertEqual(contact_id, changed["contact_id"])

    def test_real_embedded_photo_is_selected_instead_of_uid(self):
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            contact = store.upsert_vcard(
                "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:PHOTO:synthetic\r\nFN:Example\r\n"
                "PHOTO;ENCODING=B;TYPE=PNG:iVBORw0KGgo=\r\nEND:VCARD\r\n", "admin")
            self.assertTrue(store.has_photo(contact))
            self.assertEqual((b"\x89PNG\r\n\x1a\n", "image/png"),
                             store.photo(contact["contact_id"], "admin"))

    def test_uid_line_breaks_rejected_before_trimming(self):
        for version in ("3.0", "4.0"):
            for uid in (r"\nknown", r"known\N", r"\n", r" \Nknown\n ", r"known\nother"):
                for target in ("", "existing"):
                    with self.subTest(version=version, uid=uid, target=target):
                        card = "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}",
                                           "FN:Example", f"UID:{uid}", "END:VCARD", ""))
                        with self.assertRaisesRegex(ValueError, "UID must not contain line breaks"):
                            ContactStore._vcard_values(card, target)

    def test_uid_valid_literal_backslash_and_padding(self):
        for raw, expected in ((r"known\\n", r"known\n"), ("  known  ", "known")):
            with self.subTest(raw=raw):
                card = "\r\n".join(("BEGIN:VCARD", "VERSION:4.0",
                                   "FN:Example", f"UID:{raw}", "END:VCARD", ""))
                values, _, _ = ContactStore._vcard_values(card)
                self.assertEqual(expected, values["custom_vcard_uid"])

    def test_invalid_uid_cannot_change_existing_contact(self):
        def card(uid, name):
            return "\r\n".join(("BEGIN:VCARD", "VERSION:4.0", f"FN:{name}",
                               f"UID:{uid}", "END:VCARD", ""))
        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            existing = store.upsert_vcard(card("known", "Original"), "admin")
            before = store.contacts("admin")
            with self.assertRaisesRegex(ValueError, "UID must not contain line breaks"):
                store.import_vcards(card("new", "New") + card(r"known\n", "Changed"), "admin")
            self.assertEqual(before, store.contacts("admin"))
            with self.assertRaisesRegex(ValueError, "UID must not contain line breaks"):
                store.conditional_upsert_vcard(card(r"\nknown", "Changed"),
                                               "carddav:admin", existing["contact_id"])
            self.assertEqual(before, store.contacts("admin"))

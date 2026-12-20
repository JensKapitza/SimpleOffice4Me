import tempfile
import unittest
from pathlib import Path

from app.contact_management import ContactManagement
from app.contact_store import ContactStore


class ContactMetadataRoundtripTest(unittest.TestCase):
    def test_normal_web_edit_preserves_tags_groups_and_merge_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = ContactStore(root)
            contact = store.upsert({"display_name": "Amy", "email": "a@example.test"}, "admin")
            manager = ContactManagement(root)
            manager.update_metadata(contact["contact_id"], "admin", ["Kunde"], ["Nord"])

            changed = store.upsert({"display_name": "Amy", "email": "neu@example.test"}, "admin", contact["contact_id"])

            self.assertEqual(["Kunde"], changed["tags"])
            self.assertEqual(["Nord"], changed["groups"])

    def test_vcard_categories_and_simpleoffice_groups_roundtrip(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = ContactStore(root)
            card = (
                "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:amy-1\r\n"
                "FN:Amy Beispiel\r\nN:Beispiel;Amy;;;\r\n"
                "EMAIL:amy@example.test\r\n"
                "CATEGORIES:Kunde,VIP\r\n"
                "X-SIMPLEOFFICE-GROUP:Projekt A,Familie\r\n"
                "END:VCARD\r\n"
            )

            contact = store.upsert_vcard(card, "carddav:admin")
            exported = store.vcard(contact["contact_id"], "admin")

            self.assertEqual(["Kunde", "VIP"], contact["tags"])
            self.assertEqual(["Familie", "Projekt A"], contact["groups"])
            self.assertIn("CATEGORIES:Kunde,VIP", exported)
            self.assertIn("X-SIMPLEOFFICE-GROUP:Familie,Projekt A", exported)

    def test_carddav_update_can_clear_categories_but_preserves_server_groups(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = ContactStore(root)
            contact = store.upsert({"display_name": "Ruby"}, "admin", "ruby-1")
            ContactManagement(root).update_metadata(contact["contact_id"], "admin", ["Privat"], ["Familie"])
            card = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:ruby-1\r\nFN:Ruby Neu\r\nEND:VCARD\r\n"

            changed = store.conditional_upsert_vcard(card, "carddav:admin", "ruby-1")

            self.assertEqual([], changed["tags"])
            self.assertEqual(["Familie"], changed["groups"])


    def test_bulk_vcard_repeated_categories_and_groups_survive_roundtrip(self):
        card = (
            "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:multi-meta\r\nFN:Synthetic\r\n"
            "CATEGORIES:Alpha,Shared\r\nCATEGORIES:Beta,Shared\r\n"
            "CATEGORIES:One\\,Two\r\nCATEGORIES:\r\n"
            "X-SIMPLEOFFICE-GROUP:North\r\nX-SIMPLEOFFICE-GROUP:South,North\r\n"
            "X-SIMPLEOFFICE-GROUP:\r\nEND:VCARD\r\n"
        )
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card, "admin"))
            contact = store.contacts("admin")[0]
            self.assertEqual(["Alpha", "Beta", "One,Two", "Shared"], contact["tags"])
            self.assertEqual(["North", "South"], contact["groups"])
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(store.export_vcards("admin"), "admin"))
            copy = restored.contacts("admin")[0]
            self.assertEqual(contact["tags"], copy["tags"])
            self.assertEqual(contact["groups"], copy["groups"])

    def test_vcard_explicit_empty_groups_still_clear_groups(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            card = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:clear-meta\r\nFN:Synthetic\r\n"
            store.upsert_vcard(card + "X-SIMPLEOFFICE-GROUP:North\r\nEND:VCARD\r\n", "admin")
            changed = store.upsert_vcard(card + "X-SIMPLEOFFICE-GROUP:\r\nEND:VCARD\r\n", "admin")
            self.assertEqual([], changed["groups"])


    def test_carddav_preserves_unknown_fields_with_distinct_quoted_parameters(self):
        prefix = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:quoted-labels\r\nFN:Synthetic\r\n"
        suffix = "\r\nEND:VCARD\r\n"
        old = 'X-CUSTOM;X-LABEL="team:one":old'
        new = 'X-CUSTOM;X-LABEL="team:two":new'
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            store.upsert_vcard(prefix + old + suffix, "admin")
            changed = store.conditional_upsert_vcard(prefix + new + suffix, "carddav:admin", "quoted-labels")
            self.assertTrue({old, new}.issubset(changed["fields"].values()))
            updated = new.replace(":new", ":changed")
            changed = store.conditional_upsert_vcard(prefix + updated + suffix, "carddav:admin", "quoted-labels")
            self.assertTrue({old, updated}.issubset(changed["fields"].values()))
            self.assertNotIn(new, changed["fields"].values())


    def test_carddav_preserves_unknown_fields_with_case_distinct_parameters(self):
        prefix = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:case-labels\r\nFN:Synthetic\r\n"
        suffix = "\r\nEND:VCARD\r\n"
        old = 'X-CUSTOM;X-LABEL="Team":old'
        new = 'X-CUSTOM;X-LABEL="TEAM":new'
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            store.upsert_vcard(prefix + old + suffix, "admin")
            changed = store.conditional_upsert_vcard(prefix + new + suffix, "carddav:admin", "case-labels")
            self.assertTrue({old, new}.issubset(changed["fields"].values()))
            updated = new.replace(":new", ":changed")
            changed = store.conditional_upsert_vcard(prefix + updated + suffix, "carddav:admin", "case-labels")
            self.assertTrue({old, updated}.issubset(changed["fields"].values()))
            self.assertNotIn(new, changed["fields"].values())


if __name__ == "__main__":
    unittest.main()

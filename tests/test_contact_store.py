import tempfile
import unittest
import base64
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from app.contact_store import ContactStore


class ContactStoreTest(unittest.TestCase):
    def test_deleted_contact_can_be_restored(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            contact = store.upsert({"display_name": "Archiv", "phone": "123"}, "admin")
            store.delete(contact["contact_id"], "admin")
            deleted = store.deleted_contacts("admin")
            self.assertEqual("123", deleted[0]["contact"]["fields"]["phone"])
            restored = store.restore_deleted(deleted[0]["archive_id"], "admin")
            self.assertEqual(contact["contact_id"], restored["contact_id"])
            self.assertEqual([], store.deleted_contacts("admin"))

    def test_legacy_contact_without_owner_is_not_visible_to_every_user(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            contact = store.upsert({"display_name": "Privatkontakt"}, "admin")
            payload = store._read(store.contacts_path, {"contacts": []})
            payload["contacts"][0].pop("owner")
            from app.document_store import atomic_json_write
            atomic_json_write(store.contacts_path, payload)

            self.assertEqual([contact["contact_id"]], [item["contact_id"] for item in store.contacts("admin")])
            self.assertEqual([], store.contacts("other"))

    def test_contact_can_be_edited_and_shared_with_another_user(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            contact = store.upsert({"display_name": "Amy Beispiel", "email": "alt@example.test"}, "admin")

            store.share(contact["contact_id"], ["jens"], "admin")
            changed = store.upsert(
                {"display_name": "Amy Beispiel", "email": "neu@example.test"},
                "jens",
                contact["contact_id"],
            )

            self.assertEqual("admin", changed["owner"])
            self.assertEqual(["jens"], changed["managers"])
            self.assertEqual("neu@example.test", changed["fields"]["email"])
            self.assertEqual("jens", changed["changes"][-1]["actor"])
            self.assertEqual([contact["contact_id"]], [item["contact_id"] for item in store.contacts("jens")])
            self.assertEqual([], store.contacts("other"))

    def test_only_owner_can_change_contact_sharing(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            contact = store.upsert({"display_name": "Ruby Beispiel"}, "admin")
            store.share(contact["contact_id"], ["jens"], "admin")

            with self.assertRaisesRegex(ValueError, "only the contact owner"):
                store.share(contact["contact_id"], ["other"], "jens")

    def test_search_covers_visible_standard_custom_and_address_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            contact = store.upsert({"display_name": "Fensterbau Meier", "email": "team@meier.test", "custom_customer_number": "K-4711"}, "admin")
            store.add_address(contact["contact_id"], "Werkstatt", "Klaubergstraße 1, Duisburg", "admin")

            self.assertEqual([contact["contact_id"]], [item["contact_id"] for item in store.search("4711", "admin")])
            self.assertEqual([contact["contact_id"]], [item["contact_id"] for item in store.search("Klauberg", "admin")])
            self.assertEqual([], store.search("Meier", "other"))

    def test_search_and_address_matches_reuse_preloaded_contacts(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            contact = store.upsert({"display_name": "Vorab geladen"}, "admin")
            store.add_address(contact["contact_id"], "Work", "Weserstr. 27", "admin")
            loaded = store.contacts("admin")

            with patch.object(store, "contacts", side_effect=AssertionError("contact store reread")):
                result = store.search("Weser", "admin", contacts=loaded)
                matches = store.address_matches(loaded)

            self.assertEqual([contact["contact_id"]], [item["contact_id"] for item in result])
            self.assertEqual({}, matches)

    def test_parallel_carddav_writes_do_not_lose_contacts_or_conflict_in_git(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)

            def create(number: int):
                return ContactStore(root).upsert(
                    {"display_name": f"Kontakt {number}", "email": f"{number}@example.test"},
                    "carddav:admin",
                    f"thunderbird-{number}",
                )

            with ThreadPoolExecutor(max_workers=8) as executor:
                contacts = list(executor.map(create, range(20)))

            self.assertEqual(20, len(contacts))
            self.assertEqual(20, len(ContactStore(root).contacts("admin")))
            self.assertTrue((root / ".simpleoffice-history" / ".git").is_dir())

    def test_vcard_import_unfolds_and_decodes_text_values(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            card = (
                "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:thunderbird-1\r\n"
                "FN:Dr. Amy\\, Bei\r\n spiel\\nWerkstatt\r\n"
                "N:Bei\\;spiel;A\\,my;;;\r\n"
                "item1.EMAIL;TYPE=work:amy@example.test\r\n"
                "ORG:Muster\\, GmbH\r\nEND:VCARD\r\n"
            )

            contact = store.upsert_vcard(card, "admin")

            self.assertEqual("thunderbird-1", contact["contact_id"])
            self.assertEqual("Dr. Amy, Beispiel\nWerkstatt", contact["fields"]["display_name"])
            self.assertEqual("Bei;spiel", contact["fields"]["last_name"])
            self.assertEqual("A,my", contact["fields"]["first_name"])
            self.assertEqual("amy@example.test", contact["fields"]["email"])
            self.assertEqual("Muster, GmbH", contact["fields"]["company"])

            exported = store.vcard(contact["contact_id"], "admin")
            self.assertIn("FN:Dr. Amy\\, Beispiel\\nWerkstatt", exported)
            self.assertIn("N:Bei\\;spiel;A\\,my;;;", exported)

    def test_single_vcard_requires_complete_supported_envelope(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            invalid = (
                "FN:Amy\r\n",
                "BEGIN:VCARD\r\nVERSION:2.1\r\nFN:Amy\r\nEND:VCARD\r\n",
                "BEGIN:VCARD\r\nFN:Amy\r\nVERSION:4.0\r\nEND:VCARD\r\n",
                "BEGIN:VCARD\r\nVERSION:4.0\r\nEND:VCARD\r\n",
            )
            for card in invalid:
                with self.subTest(card=card):
                    with self.assertRaises(ValueError):
                        store.upsert_vcard(card, "admin")
            self.assertEqual([], store.contacts("admin"))

    def test_uri_uid_gets_safe_resource_id_but_roundtrips_original_uid(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            uid = "urn:uuid:amy/example?device=phone"
            card = (
                "BEGIN:VCARD\r\nVERSION:4.0\r\n"
                f"UID:{uid}\r\nFN:Amy Beispiel\r\nEND:VCARD\r\n"
            )
            contact = store.upsert_vcard(card, "admin")
            self.assertTrue(contact["contact_id"].startswith("vcard-"))
            self.assertNotIn("/", contact["contact_id"])
            self.assertEqual(uid, contact["fields"]["vcard_uid"])
            self.assertIn(f"UID:{uid}\r\n", store.vcard(contact["contact_id"], "admin"))

            again = store.upsert_vcard(card.replace("Amy Beispiel", "Amy Neu"), "admin")
            self.assertEqual(contact["contact_id"], again["contact_id"])
            self.assertEqual("Amy Neu", again["fields"]["display_name"])

    def test_long_utf8_lines_are_folded_to_75_octets_and_unfold_cleanly(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            note = "Grüße " + ("äöüß" * 80)
            contact = store.upsert(
                {"display_name": "Langer Kontakt", "note": note},
                "admin",
                "long-contact",
            )
            exported = store.vcard(contact["contact_id"], "admin")
            physical = [line for line in exported.split("\r\n") if line]
            self.assertTrue(all(len(line.encode("utf-8")) <= 75 for line in physical))
            reimported = store.upsert_vcard(exported, "admin", "roundtrip")
            self.assertEqual(note, reimported["fields"]["note"])

    def test_imported_adr_is_structured_and_not_duplicated_on_export(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            card = (
                "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:addressed\r\nFN:Ada Example\r\n"
                "ADR;TYPE=HOME:Postfach 3;Haus 2;Musterstr. 1;Berlin;BE;10115;DE\r\n"
                "END:VCARD\r\n"
            )
            contact = store.upsert_vcard(card, "admin")
            self.assertEqual(1, len(contact["addresses"]))
            components = contact["addresses"][0]["components"]
            self.assertEqual("Postfach 3", components["po_box"])
            self.assertEqual("Haus 2", components["extended"])
            self.assertEqual("Musterstr. 1", components["street"])
            self.assertFalse(any(key.startswith("vcard_") and str(value).startswith("ADR") for key, value in contact["fields"].items()))
            exported = store.vcard(contact["contact_id"], "admin").replace("\r\n ", "")
            self.assertEqual(1, exported.count("ADR;TYPE=home:"))

    def test_bulk_vcard_import_validates_every_card_before_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            content = (
                "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:valid-one\r\nFN:Valid\r\nEND:VCARD\r\n"
                "BEGIN:VCARD\r\nVERSION:2.1\r\nUID:invalid-two\r\nFN:Invalid\r\nEND:VCARD\r\n"
            )
            with self.assertRaises(ValueError):
                store.import_vcards(content, "admin")
            self.assertEqual([], store.contacts("admin"))


    @staticmethod
    def _bulk_card(uid=None, name="Synthetic"):
        identity = f"UID:{uid}\r\n" if uid is not None else ""
        return f"BEGIN:VCARD\r\nVERSION:4.0\r\n{identity}FN:{name}\r\nEND:VCARD\r\n"

    def test_bulk_vcard_rejects_read_only_target_before_any_write(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            store.upsert_vcard(self._bulk_card("foreign", "Original"), "other")
            store.share("foreign", [], "other", readers=["admin"])
            before = store.contacts_path.read_bytes()
            cards = "".join(self._bulk_card(f"new-{index}") for index in range(20))
            with self.assertRaisesRegex(ValueError, "record 21; no contacts imported"):
                store.import_vcards(cards + self._bulk_card("foreign", "Changed"), "admin")
            self.assertEqual(before, store.contacts_path.read_bytes())
            self.assertEqual("Original", store.get("foreign", "other")["fields"]["display_name"])

    def test_bulk_vcard_preflights_before_shared_updates(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            store.upsert_vcard(self._bulk_card("shared", "Original"), "other")
            store.share("shared", ["admin"], "other")
            store.upsert_vcard(self._bulk_card("foreign"), "other")
            before = store.contacts_path.read_bytes()
            changed = self._bulk_card("shared", "Changed")
            with self.assertRaisesRegex(ValueError, "record 2; no contacts imported"):
                store.import_vcards(changed + self._bulk_card("foreign"), "admin")
            self.assertEqual(before, store.contacts_path.read_bytes())
            self.assertEqual(2, store.import_vcards(changed + self._bulk_card("new"), "admin"))
            shared = store.get("shared", "other")
            self.assertEqual("Changed", shared["fields"]["display_name"])
            self.assertEqual("other", shared["owner"])
            self.assertEqual(["admin"], shared["managers"])
            self.assertEqual("admin", store.get("new", "admin")["owner"])

    def test_bulk_vcard_rejects_repeated_uid_before_any_write(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            before = store.upsert_vcard(self._bulk_card("demo-0", "Existing"), "admin")
            cards = "".join(self._bulk_card(f"demo-{index}") for index in range(20))
            with self.assertRaisesRegex(ValueError, "record 21"):
                store.import_vcards(cards + self._bulk_card("demo-0", "Changed"), "admin")
            self.assertEqual([before], store.contacts("admin"))

    def test_bulk_vcard_rejects_identical_and_mapped_uid_collisions(self):
        from app.vcard_utils import safe_resource_id

        uri = "urn:uuid:00000000-0000-4000-8000-000000000001"
        for first, second in (
            (self._bulk_card("same"), self._bulk_card("same")),
            (self._bulk_card(uri), self._bulk_card(safe_resource_id(uri))),
        ):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as temp:
                store = ContactStore(temp)
                with self.assertRaisesRegex(ValueError, "record 2"):
                    store.import_vcards(first + second, "admin")
                self.assertEqual([], store.contacts("admin"))

    def test_bulk_vcard_distinct_and_uidless_records_are_not_dropped(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            cards = "".join(self._bulk_card(f"demo-{index}") for index in range(21))
            cards += self._bulk_card() + self._bulk_card()
            self.assertEqual(23, store.import_vcards(cards, "admin"))
            self.assertEqual(23, len(store.contacts("admin")))

    def test_bulk_vcard_rejects_unretainable_raw_property_before_writing(self):
        cases = (
            ("X-DETAIL:" + "a" * 4000, "without loss"),
            ("item.BEGIN;X-LABEL=x:VCARD", "envelope property"),
            ("X-DETAIL:a\x00b", "control character"),
        )
        for raw, error in cases:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as temp:
                store = ContactStore(temp)
                existing = store.upsert({"display_name": "Existing"}, "admin")
                before = store.contacts("admin")
                bad = self._bulk_card("bad-extra", "Bad").replace("END:VCARD", raw + "\r\nEND:VCARD")
                with self.assertRaisesRegex(ValueError, error):
                    store.import_vcards(self._bulk_card("first", "First") + bad, "admin")
                self.assertEqual(before, store.contacts("admin"))
                self.assertEqual(existing, store.get(existing["contact_id"], "admin"))

    def test_bulk_vcard_literal_marker_is_data(self):
        from app.vcard_utils import unfold_vcard_lines

        raw = "X-DETAIL:BEGIN:VCARD"
        second = self._bulk_card("literal", "Synthetic").replace("END:VCARD", raw + "\r\nEND:VCARD")
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            self.assertEqual(2, store.import_vcards(self._bulk_card("first") + second, "admin"))
            self.assertIn(raw, store.get("literal", "admin")["fields"].values())
            self.assertIn(raw, unfold_vcard_lines(store.vcard("literal", "admin")))

    def test_vcard_raw_property_at_limit_roundtrips(self):
        from app.vcard_utils import unfold_vcard_lines

        raw = "X-DETAIL:" + "a" * (4000 - len("X-DETAIL:"))
        card = self._bulk_card("raw-limit", "Synthetic").replace("END:VCARD", raw + "\r\nEND:VCARD")
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(temp)
            self.assertEqual(1, store.import_vcards(card, "admin"))
            contact = store.get("raw-limit", "admin")
            self.assertIn(raw, contact["fields"].values())
            self.assertIn(raw, unfold_vcard_lines(store.vcard("raw-limit", "admin")))

    def test_invalid_embedded_photo_is_rejected_during_import(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            card = (
                "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:bad-photo\r\nFN:Bad Photo\r\n"
                "PHOTO;ENCODING=B;TYPE=PNG:not-valid-base64!\r\nEND:VCARD\r\n"
            )
            with self.assertRaisesRegex(ValueError, "base64"):
                store.upsert_vcard(card, "admin")
            self.assertEqual([], store.contacts("admin"))

    def test_carddav_full_vcard_can_remove_structured_address(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            card = (
                "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:address-clear\r\nFN:Ada\r\n"
                "ADR;TYPE=HOME:;;Musterstr. 1;Berlin;;10115;DE\r\nEND:VCARD\r\n"
            )
            contact = store.upsert_vcard(card, "admin")
            self.assertEqual(1, len(contact["addresses"]))
            reduced = (
                "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:address-clear\r\nFN:Ada\r\nEND:VCARD\r\n"
            )
            changed = store.conditional_upsert_vcard(
                reduced, "carddav:admin", contact["contact_id"]
            )
            self.assertEqual([], changed["addresses"])

    def test_embedded_png_photo_is_decoded_without_truncation(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            payload = b"\x89PNG\r\n\x1a\n" + b"photo" * 1000
            encoded = base64.b64encode(payload).decode("ascii")
            card = f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:photo-1\r\nFN:Photo Person\r\nPHOTO;ENCODING=B;TYPE=PNG:{encoded}\r\nEND:VCARD\r\n"
            contact = store.upsert_vcard(card, "admin")

            decoded, media_type = store.photo(contact["contact_id"], "admin")
            self.assertEqual(payload, decoded)
            self.assertEqual("image/png", media_type)
            exported = store.vcard(contact["contact_id"], "admin")
            unfolded = exported.replace("\r\n ", "")
            self.assertIn(encoded, unfolded)
            self.assertTrue(all(len(line.encode("utf-8")) <= 75 for line in exported.split("\r\n") if line))

    def test_structured_address_keeps_state_and_formats_by_country(self):
        with tempfile.TemporaryDirectory() as temp:
            store = ContactStore(Path(temp))
            contact = store.upsert({"display_name": "Ada"}, "admin")
            address = store.add_address(contact["contact_id"], "Work", "", "admin", {
                "street": "1 Market St", "city": "San Francisco", "state": "CA", "postal": "94105", "country": "US",
            })
            self.assertEqual("1 Market St\nSan Francisco, CA 94105\nUS", address["value"])
            exported = store.vcard(contact["contact_id"], "admin")
            self.assertIn("ADR;TYPE=work:;;1 Market St;San Francisco;CA;94105;US", exported)


if __name__ == "__main__":
    unittest.main()

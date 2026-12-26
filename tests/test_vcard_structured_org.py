import tempfile
import unittest
from unittest.mock import patch

from app.contact_store import ContactStore, VCARD_EXPORT_CONFIG_KEY, VCARD_EXPORT_FIELDS
from app.vcard_utils import property_name, retain_structured_tail, structured_tail_for_export, unfold_vcard_lines


TAIL = r"Team\;A;  Lab "
PRIMARY = r"ORG:First\, Inc;Department;" + TAIL


def card(*properties, version="4.0"):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Synthetic", *properties, "END:VCARD", ""))


def organizations(content):
    return [line for line in unfold_vcard_lines(content) if property_name(line) == "ORG"]


class VcardStructuredOrganizationTests(unittest.TestCase):
    def test_parser_keeps_encoded_subordinate_components(self):
        for version in ("3.0", "4.0"):
            for raw, tail in ((PRIMARY[4:], TAIL), ("First;;Team", "Team"), ("First;Department;", "")):
                with self.subTest(version=version, raw=raw):
                    values, _, _ = ContactStore._vcard_values(card("ORG:" + raw, version=version))
                    self.assertEqual("ORG:;;" + tail, values["custom_vcard_org_tail"])
                    self.assertEqual(tail, structured_tail_for_export(values["custom_vcard_org_tail"], "ORG"))
        values, _, _ = ContactStore._vcard_values(card("ORG:First;Department"))
        self.assertNotIn("custom_vcard_org_tail", values)
        with self.assertRaisesRegex(ValueError, "cannot be preserved"):
            ContactStore._vcard_values(card("ORG:First;Department;" + "x" * 4000))

    def test_invalid_tail_and_name_prefix_cannot_be_exported(self):
        store = object.__new__(ContactStore)
        fields = {"display_name": "Synthetic", "company": "First", "department": "Dept"}
        contact = {"contact_id": "synthetic", "fields": fields}
        with patch.object(store, "get", return_value=contact), patch.object(
            store, "vcard_export_fields", side_effect=lambda: set(VCARD_EXPORT_FIELDS)
        ):
            for invalid in ("ORG:;;a\r\nUID:other", "ORG:;;a\x00", "N:;;secret", "X-PRIVATE:secret", "ORG:;;" + "x" * 4000):
                with self.subTest(invalid=invalid[:30]):
                    fields["vcard_org_tail"] = invalid
                    self.assertIsNone(structured_tail_for_export(invalid, "ORG"))
                    self.assertEqual(["ORG:First;Dept"], organizations(store.vcard("synthetic", "admin")))
                    self.assertNotIn("secret", store.vcard("synthetic", "admin", {"unknown_properties"}))
                    self.assertFalse(store.has_photo(contact))
        self.assertEqual("", retain_structured_tail("First;Dept", "ORG"))

    def test_dav_omission_preserves_tail_when_either_field_is_hidden(self):
        store = object.__new__(ContactStore)
        existing = {"company": "First", "department": "Dept", "vcard_org_tail": "ORG:;;" + TAIL}
        for released, incoming in (({"company"}, {"company": "First"}), ({"department"}, {}), ({"unknown_properties"}, {})):
            with self.subTest(released=released):
                self.assertEqual(existing, store._preserve_carddav_fields(incoming, existing, released))
        self.assertEqual({"company": "First"}, store._preserve_carddav_fields(
            {"company": "First"}, existing, {"company", "department"}
        ))
        invalid = {"vcard_org_tail": "ORG:;;a\x00"}
        self.assertEqual(invalid, store._preserve_carddav_fields({}, invalid, {"company", "department"}))

    def test_store_roundtrip_and_hidden_subordinate_components(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card(PRIMARY), "admin"))
            cid = store.contacts("admin")[0]["contact_id"]
            self.assertEqual([PRIMARY], organizations(store.vcard(cid, "admin")))
            store.patch_fields(cid, {"company": "Renamed"}, "admin")
            exported = store.vcard(cid, "admin")
            self.assertEqual(["ORG:Renamed;Department;" + TAIL], organizations(exported))
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, "admin"))
            self.assertEqual("ORG:;;" + TAIL, restored.get(cid, "admin")["fields"]["vcard_org_tail"])
            schema = store.schema()
            aliases = dict(schema["aliases"])
            for hidden, expected in (("company", []), ("department", ["ORG:Renamed"])):
                aliases[VCARD_EXPORT_CONFIG_KEY] = [field for field in VCARD_EXPORT_FIELDS if field != hidden]
                store.save_schema(schema["required"], aliases, "admin")
                reduced = store.vcard(cid, "admin")
                self.assertEqual(expected, organizations(reduced))
                updated = store.conditional_upsert_vcard(reduced, "carddav:admin", cid)
                self.assertEqual("ORG:;;" + TAIL, updated["fields"]["vcard_org_tail"])
                self.assertEqual("Department", updated["fields"]["department"])

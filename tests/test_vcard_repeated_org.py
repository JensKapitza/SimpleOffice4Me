import tempfile
import unittest
from unittest.mock import patch

from app.contact_store import ContactStore, VCARD_EXPORT_CONFIG_KEY, VCARD_EXPORT_FIELDS
from app.vcard_utils import property_name, unfold_vcard_lines


PRIMARY = r"ORG:First\, Inc;Department"
SECONDARY = r'item2.ORG;TYPE=work;X-LABEL="a:b;c":Second\; GmbH;Unit;Team'
FIELDS = {"display_name": "Synthetic", "company": "First, Inc", "department": "Department", "vcard_000_org": SECONDARY}


def card(*properties, version="4.0"):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Synthetic",
                       *properties, "END:VCARD", ""))


def organizations(content):
    return [line for line in unfold_vcard_lines(content) if property_name(line) == "ORG"]


class VcardRepeatedOrganizationTests(unittest.TestCase):
    def test_parser_keeps_first_and_retains_extra(self):
        for version in ("3.0", "4.0"):
            with self.subTest(version=version):
                values, _, _ = ContactStore._vcard_values(card(PRIMARY, SECONDARY, version=version))
                self.assertEqual("First, Inc", values["company"])
                self.assertEqual("Department", values["department"])
                self.assertEqual(SECONDARY, values["custom_vcard_000_org"])

    def test_oversized_additional_organization_fails(self):
        with self.assertRaisesRegex(ValueError, "cannot be preserved"):
            ContactStore._vcard_values(card(PRIMARY, "ORG:" + "x" * 4000))

    def test_export_requires_both_releases_for_additional_organization(self):
        store = object.__new__(ContactStore)
        contact = {"contact_id": "synthetic", "fields": FIELDS}
        with patch.object(store, "get", create=True, return_value=contact), patch.object(
            store, "vcard_export_fields", create=True, side_effect=lambda: set(VCARD_EXPORT_FIELDS)
        ):
            for released, expected in (
                ({"company", "department"}, [PRIMARY, SECONDARY]),
                ({"company", "unknown_properties"}, [r"ORG:First\, Inc"]),
                ({"department", "unknown_properties"}, []),
                ({"unknown_properties"}, []),
            ):
                with self.subTest(released=released):
                    self.assertEqual(expected, organizations(store.vcard("synthetic", "admin", released)))

    def test_dav_policy_preserves_organizations_hidden_by_either_release(self):
        store = object.__new__(ContactStore)
        existing = {key: value for key, value in FIELDS.items() if key != "display_name"}
        for released, incoming in (
            ({"company", "unknown_properties"}, {"company": "First, Inc"}),
            ({"department", "unknown_properties"}, {}),
            ({"unknown_properties"}, {}),
        ):
            with self.subTest(released=released):
                self.assertEqual(existing, store._preserve_carddav_fields(incoming, existing, released))
        self.assertEqual({"company": "First, Inc"}, store._preserve_carddav_fields(
            {"company": "First, Inc"}, existing, {"company", "department"}
        ))

    def test_store_roundtrip_and_hidden_dav_fields(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card(PRIMARY, SECONDARY), "admin"))
            cid = store.contacts("admin")[0]["contact_id"]
            exported = store.vcard(cid, "admin")
            self.assertEqual([PRIMARY, SECONDARY], organizations(exported))
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, "admin"))
            for key, value in FIELDS.items():
                self.assertEqual(value, restored.get(cid, "admin")["fields"][key])
            schema = store.schema()
            aliases = dict(schema["aliases"])
            for hidden in ("company", "department"):
                aliases[VCARD_EXPORT_CONFIG_KEY] = [field for field in VCARD_EXPORT_FIELDS if field != hidden]
                store.save_schema(schema["required"], aliases, "admin")
                reduced = store.vcard(cid, "admin")
                self.assertNotIn(SECONDARY, organizations(reduced))
                updated = store.conditional_upsert_vcard(reduced, "carddav:admin", cid)
                for key, value in FIELDS.items():
                    self.assertEqual(value, updated["fields"][key])

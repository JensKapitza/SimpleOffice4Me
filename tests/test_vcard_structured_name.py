import tempfile
import unittest
from unittest.mock import patch

from app.contact_store import ContactStore, VCARD_EXPORT_CONFIG_KEY, VCARD_EXPORT_FIELDS
from app.vcard_utils import name_tail_for_export, property_name, retain_name_tail, unfold_vcard_lines


TAIL = r"  Mira,May;Dr.\, med.;Jr. "
PRIMARY = r"N:Doe\;Smith;Ada;" + TAIL


def card(*properties, version="4.0"):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Synthetic", *properties, "END:VCARD", ""))


def names(content):
    return [line for line in unfold_vcard_lines(content) if property_name(line) == "N"]


class VcardStructuredNameTests(unittest.TestCase):
    def test_helpers_preserve_encoded_components(self):
        for raw, tail in (
            (PRIMARY[2:], TAIL),
            (r"Doe;Ada;A\;B;Dr\, med.;III", r"A\;B;Dr\, med.;III"),
            ("Doe;Ada;;Dr.;III;extra", ";Dr.;III;extra"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual("N:;;" + tail, retain_name_tail(raw))
                self.assertEqual(tail, name_tail_for_export(retain_name_tail(raw)))
        for raw in ("Doe;Ada;;;", "Doe;Ada", "Doe;Ada;"):
            self.assertEqual("", retain_name_tail(raw))

    def test_parser_retains_tail_and_rejects_repeated_or_oversized_name(self):
        for version in ("3.0", "4.0"):
            with self.subTest(version=version):
                values, _, _ = ContactStore._vcard_values(card(PRIMARY, version=version))
                self.assertEqual("Doe;Smith", values["last_name"])
                self.assertEqual("Ada", values["first_name"])
                self.assertEqual("N:;;" + TAIL, values["custom_vcard_n_tail"])
                for bad in ((PRIMARY, "N:Other;Name;;;"), ("N:Doe;Ada;" + "x" * 4000 + ";;",)):
                    with self.assertRaisesRegex(ValueError, "cannot be preserved"):
                        ContactStore._vcard_values(card(*bad, version=version))

    def test_export_is_name_scoped_and_invalid_tail_is_not_emitted(self):
        store = object.__new__(ContactStore)
        fields = {"display_name": "Synthetic", "first_name": "New", "last_name": "Renamed",
                  "vcard_n_tail": "N:;;" + TAIL}
        contact = {"contact_id": "synthetic", "fields": fields}
        with patch.object(store, "get", return_value=contact), patch.object(
            store, "vcard_export_fields", side_effect=lambda: set(VCARD_EXPORT_FIELDS)
        ):
            self.assertEqual(["N:Renamed;New;" + TAIL], names(store.vcard("synthetic", "admin", {"name"})))
            self.assertEqual([], names(store.vcard("synthetic", "admin", {"unknown_properties"})))
            for invalid in ("N:;;a\r\nUID:other", "N:;;a\x00", "X-PRIVATE:secret", "N:;;" + "a" * 4000):
                with self.subTest(invalid=invalid[:30]):
                    fields["vcard_n_tail"] = invalid
                    self.assertIsNone(name_tail_for_export(invalid))
                    self.assertEqual(["N:Renamed;New;;;"], names(store.vcard("synthetic", "admin", {"name"})))
                    self.assertNotIn("X-PRIVATE:secret", store.vcard("synthetic", "admin", {"unknown_properties"}))

    def test_dav_omission_preserves_hidden_tail_and_allows_visible_edits(self):
        store = object.__new__(ContactStore)
        existing = {"first_name": "Ada", "last_name": "Doe", "vcard_n_tail": "N:;;" + TAIL}
        self.assertEqual(existing, store._preserve_carddav_fields({}, existing, {"unknown_properties"}))
        self.assertEqual({}, store._preserve_carddav_fields({}, existing, {"name"}))
        changed = {"vcard_n_tail": "N:;;New;Dr.;"}
        self.assertEqual(changed, store._preserve_carddav_fields(changed, existing, {"name"}))
        self.assertEqual(existing, store._preserve_carddav_fields(changed, existing, {"unknown_properties"}))

    def test_store_roundtrip_and_private_dav(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card(PRIMARY), "admin"))
            cid = store.contacts("admin")[0]["contact_id"]
            self.assertEqual([PRIMARY], names(store.vcard(cid, "admin")))
            store.patch_fields(cid, {"first_name": "Edited"}, "admin")
            exported = store.vcard(cid, "admin")
            self.assertEqual([r"N:Doe\;Smith;Edited;" + TAIL], names(exported))
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, "admin"))
            self.assertEqual("N:;;" + TAIL, restored.get(cid, "admin")["fields"]["vcard_n_tail"])
            schema = store.schema()
            aliases = dict(schema["aliases"])
            aliases[VCARD_EXPORT_CONFIG_KEY] = [field for field in VCARD_EXPORT_FIELDS if field != "name"]
            store.save_schema(schema["required"], aliases, "admin")
            hidden = store.vcard(cid, "admin")
            self.assertEqual([], names(hidden))
            updated = store.conditional_upsert_vcard(hidden, "carddav:admin", cid)
            self.assertEqual("N:;;" + TAIL, updated["fields"]["vcard_n_tail"])
            self.assertEqual("Edited", updated["fields"]["first_name"])

import tempfile
import unittest

from app.contact_store import ContactStore
from app.vcard_utils import property_signature, unfold_vcard_lines


class VcardAddressParameterTests(unittest.TestCase):
    def test_quoted_types(self):
        for header, expected in (
            ('ADR;TYPE="work"', "Arbeit"),
            ('item1.ADR;type="HOME,voice"', "Privat"),
            ('ADR;TYPE="home","work"', "Arbeit"),
            ("ADR;TYPE=home", "Privat"),
            ("ADR;WORK", "Arbeit"),
        ):
            with self.subTest(header=header):
                result = ContactStore._vcard_address(header + ":;;Street;City;;;DE")
                self.assertEqual(expected, result["label"])
                self.assertEqual("Street", result["components"]["street"])

    def test_quoted_extension_cannot_supply_type(self):
        for header, expected in (
            ('ADR;X-LABEL="a;TYPE=work;b"', "Adresse"),
            ('ADR;TYPE=home;X-LABEL="a:b;TYPE=work;c"', "Privat"),
            ('ADR;X-LABEL="a;b";TYPE=work', "Arbeit"),
        ):
            with self.subTest(header=header):
                self.assertEqual(expected, ContactStore._vcard_address(header + ":;;Street;City;;;DE")["label"])

    def test_signature_still_keeps_quoted_parameter_together(self):
        self.assertEqual(
            property_signature('ADR;X-LABEL="a:b;c";TYPE=HOME:;;One;;;;'),
            property_signature('adr;type=home;x-label="a:b;c":;;Two;;;;'),
        )
        self.assertNotEqual(
            property_signature('ADR;X-LABEL="a:b;c":;;One;;;;'),
            property_signature('ADR;X-LABEL="a:b;d":;;One;;;;'),
        )

    def test_import_export_keeps_home_and_work_classification(self):
        card = "\r\n".join((
            "BEGIN:VCARD", "VERSION:4.0", "FN:Synthetic",
            'ADR;TYPE="WORK":;;Office;City;;;DE',
            'ADR;TYPE=home;X-LABEL="a;TYPE=work;b":;;House;City;;;DE',
            "END:VCARD", "",
        ))
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            store = ContactStore(source)
            self.assertEqual(1, store.import_vcards(card, "admin"))
            contact = store.contacts("admin")[0]
            self.assertEqual({"Office": "Arbeit", "House": "Privat"}, {
                a["components"]["street"]: a["label"] for a in contact["addresses"]
            })
            exported = store.vcard(contact["contact_id"], "admin")
            self.assertIn("ADR;TYPE=work:;;Office;City;;;DE", unfold_vcard_lines(exported))
            self.assertIn("ADR;TYPE=home:;;House;City;;;DE", unfold_vcard_lines(exported))
            restored = ContactStore(target)
            self.assertEqual(1, restored.import_vcards(exported, "admin"))
            self.assertEqual({"Office": "Arbeit", "House": "Privat"}, {
                a["components"]["street"]: a["label"] for a in restored.contacts("admin")[0]["addresses"]
            })

    def test_address_component_overflow_is_rejected(self):
        for version in ("3.0", "4.0"):
            for adr in (
                "ADR:;;Street;City;;;DE;extra",
                "ADR:;;Street;City;;;DE;",
                "item1.ADR;TYPE=home:1;2;3;4;5;6;7;8;9",
            ):
                with self.subTest(version=version, adr=adr):
                    source = "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Synthetic", adr, "END:VCARD", ""))
                    with self.assertRaisesRegex(ValueError, "more than seven components"):
                        ContactStore._vcard_values(source)

    def test_address_escaped_and_short_components_still_parse(self):
        for raw, expected in (
            ("ADR:1;2;3;4;5;6;7", dict(zip(("po_box", "extended", "street", "city", "state", "postal", "country"), "1234567", strict=True))),
            ("ADR:;;Street", {"street": "Street"}),
            ("ADR:;;;;;;", {}),
            (r'item1.ADR;X-LABEL="a:b;c":;;Street\;Unit;City;;;DE', {"street": "Street;Unit", "city": "City", "country": "DE"}),
            (r"ADR:;;Back\\;City;;;DE", {"street": "Back\\", "city": "City", "country": "DE"}),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(expected, ContactStore._vcard_address(raw)["components"])

    def test_file_import_rejects_excess_components_before_any_write(self):
        def card(uid, address):
            return "\r\n".join(("BEGIN:VCARD", "VERSION:4.0", "FN:Synthetic", f"UID:{uid}", address, "END:VCARD", ""))

        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            store.import_vcards(card("existing", "ADR:;;Original;;;;"), "admin")
            before = store.contacts("admin")
            with self.assertRaisesRegex(ValueError, "more than seven components"):
                store.import_vcards(
                    card("new", "ADR:;;New;;;;")
                    + card("existing", "ADR:;;Changed;;;;;extra"),
                    "admin",
                )
            self.assertEqual(before, store.contacts("admin"))

    def test_dav_rejects_excess_components_without_changing_contact(self):
        def card(address):
            return "\r\n".join(("BEGIN:VCARD", "VERSION:4.0", "FN:Synthetic", address, "END:VCARD", ""))

        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            original = store.upsert_vcard(card("ADR:;;Original;;;;"), "admin")
            contact_id = original["contact_id"]
            before = store.get(contact_id, "admin")
            with self.assertRaisesRegex(ValueError, "more than seven components"):
                store.conditional_upsert_vcard(
                    card("ADR:;;Changed;;;;;extra"), "carddav:admin", contact_id,
                )
            self.assertEqual(before, store.get(contact_id, "admin"))

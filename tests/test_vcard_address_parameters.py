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

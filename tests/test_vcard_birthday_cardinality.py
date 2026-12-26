import tempfile
import unittest

from app.vcard_utils import validate_single_vcard


def card(version, *properties):
    return "\r\n".join(("BEGIN:VCARD", f"VERSION:{version}", "FN:Synthetic", *properties, "END:VCARD", ""))


class VcardBirthdayTests(unittest.TestCase):
    def test_duplicate_birthday_is_rejected(self):
        for version in ("3.0", "4.0"):
            for duplicate in ("BDAY:19900101", "bday:19910101", "item1.BDAY;VALUE=date:19920101", "BDAY:\r\n 19930101", "BDAY:"):
                with self.subTest(version=version, duplicate=duplicate), self.assertRaisesRegex(ValueError, "more than one BDAY"):
                    validate_single_vcard(card(version, "BDAY:19900101", duplicate))

    def test_single_or_absent_birthday_is_unchanged(self):
        for version in ("3.0", "4.0"):
            for props in ((), ("BDAY:19900101",), ("item1.BDAY;VALUE=date:19900101",)):
                with self.subTest(version=version, props=props):
                    source = card(version, *props, "NOTE:BDAY:20000101", "X-BDAY:example")
                    self.assertEqual((source.splitlines(), version), validate_single_vcard(source))

    def test_file_import_rejects_duplicate_before_writing_any_card(self):
        from app.contact_store import ContactStore

        with tempfile.TemporaryDirectory() as root:
            store = ContactStore(root)
            store.import_vcards(card("4.0", "UID:existing", "BDAY:19900101"), "admin")
            before = store.contacts("admin")
            with self.assertRaisesRegex(ValueError, "more than one BDAY"):
                store.import_vcards(
                    card("4.0", "UID:new", "BDAY:19910101")
                    + card("4.0", "UID:existing", "BDAY:19920101", "BDAY:19930101"),
                    "admin",
                )
            self.assertEqual(before, store.contacts("admin"))

import unittest

from app.vcard_utils import split_vcard_file, validate_single_vcard


class VcardEnvelopePropertyTests(unittest.TestCase):
    def test_interior_structural_properties_are_not_silently_discarded(self):
        for version in ("3.0", "4.0"):
            for extra in ("BEGIN:OTHER", "END:OTHER", "item.BEGIN:VCARD",
                          "item.END:VCARD", "BEGIN;X-TEST=1:VCARD", "END;X-TEST=1:VCARD",
                          "BEG\r\n IN:OTHER"):
                with self.subTest(version=version, extra=extra):
                    card = f"BEGIN:VCARD\r\nVERSION:{version}\r\nFN:Example\r\n{extra}\r\nEND:VCARD\r\n"
                    with self.assertRaises(ValueError):
                        validate_single_vcard(card)
                    with self.assertRaises(ValueError):
                        for record in split_vcard_file(card):
                            validate_single_vcard(record)

    def test_vcard4_requires_unadorned_version_line(self):
        for version in ("item.VERSION:4.0", "VERSION;X-TEST=1:4.0", "VERSION: 4.0"):
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    validate_single_vcard(f"BEGIN:VCARD\n{version}\nFN:Example\nEND:VCARD")

    def test_other_grouped_properties_and_literal_values_remain_unchanged(self):
        for version in ("3.0", "4.0"):
            with self.subTest(version=version):
                fields = ["item.FN:Example", "item.X-BEGIN:VCARD", "NOTE:BEGIN:OTHER", "X-END:END:VCARD"]
                card = "\n".join(["begin:vcard", f"version:{version}", *fields, "end:vcard"])
                lines, actual = validate_single_vcard(card)
                self.assertEqual(actual, version)
                self.assertEqual(lines[2:-1], fields)

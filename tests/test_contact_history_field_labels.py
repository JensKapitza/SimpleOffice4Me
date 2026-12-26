"""Render shared contact audit labels without altering raw filter keys."""
import unittest
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape


ROOT = Path(__file__).resolve().parents[1]


class ContactHistoryFieldLabelTests(unittest.TestCase):
    def setUp(self):
        env = Environment(
            loader=FileSystemLoader(ROOT / "templates"),
            autoescape=select_autoescape(("html",)),
            undefined=StrictUndefined,
        )
        self.label = env.get_template("documents/_contact_history_field.html").module.history_field_label

    def test_standard_and_repeated_fields_in_both_languages(self):
        cases = {
            "last_name": ("Nachname", "Last name"),
            "phone": ("Telefon", "Phone"),
            "vcard_000_tel": ("Telefon · vCard 1", "Phone · vCard 1"),
            "vcard_001_tel": ("Telefon · vCard 2", "Phone · vCard 2"),
            "vcard_preserved_001_tel": ("Telefon · vCard erhalten 1", "Phone · preserved vCard 1"),
            "vcard_002_email": ("E-Mail · vCard 3", "Email · vCard 3"),
            "vcard_003_x-custom": ("X-CUSTOM · vCard 4", "X-CUSTOM · vCard 4"),
            "vcard_uid": ("vCard-Kennung", "vCard identifier"),
            "custom_field": ("custom_field", "custom_field"),
            "customer_number": ("Kundennummer", "Customer number"),
        }
        for field, labels in cases.items():
            for language, expected in zip(("de", "en"), labels):
                with self.subTest(field=field, language=language):
                    self.assertEqual(expected, str(self.label(field, language)))

    def test_unknown_and_malformed_fields_are_escaped(self):
        self.assertEqual("Unknown field", str(self.label(None, "en")))
        self.assertEqual("Unbekanntes Feld", str(self.label("", "de")))
        self.assertEqual("&lt;script&gt;", str(self.label("<script>", "en")))
        self.assertEqual("vcard_not_a_number", str(self.label("vcard_not_a_number", "en")))
        self.assertEqual("&lt;IMG&gt; · vCard 1", str(self.label("vcard_000_<img>", "en")))

    def test_both_history_views_use_labels_but_keep_filter_identity(self):
        detail = (ROOT / "templates/documents/contact_detail.html").read_text(encoding="utf-8")
        audit = (ROOT / "templates/documents/contact_history.html").read_text(encoding="utf-8")
        self.assertIn('value="{{ field }}" translate="no">{{ history_field_label(field, g.language) }}', detail)
        self.assertIn('data-contact-history-field="{{ change.field }}"', detail)
        self.assertIn('{{ history_field_label(change.field, g.language) }}', detail)
        self.assertIn('value="{{ item }}" {% if item == field %}selected{% endif %} translate="no">{{ history_field_label(item, g.language) }}', audit)
        self.assertIn('{{ history_field_label(entry.field, g.language) }}', audit)
        self.assertIn('{{ entry.at }}', audit)
        self.assertIn('{{ change.at }}', detail)


if __name__ == "__main__":
    unittest.main()

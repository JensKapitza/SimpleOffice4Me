"""Revisionsichere Rechnungsadressauswahl und unveränderte Käufer-Snapshots."""
import unittest

from app.invoice_addresses import (
    invoice_address_context, invoice_address_options, invoice_buyer_snapshot,
)


def candidate(ordinal, role, street="Original 1", *, source="crm", postal="47137"):
    return {"id": f"{source}-{ordinal}", "type": role,
            "label": f"Customer\n{street}\n{postal} Duisburg",
            "street": street, "city": "Duisburg", "postal": postal,
            "state": "", "country": "DE"}


class InvoiceAddressSelectionTests(unittest.TestCase):
    def setUp(self):
        self.contact = {"contact_id": "customer-a", "fields": {"display_name": "Customer"}, "addresses": []}
        self.crm = {"vat_id": "old-vat", "tax_number": "old-tax"}
        self.candidates = [candidate(0, "shipping"), candidate(1, "billing")]
        self.options = invoice_address_options(self.contact, self.candidates)
        self.billing = self.options[1]["id"]
        self.form = {"recipient_type": "private", "recipient_contact": "Customer", "address": self.billing}

    def buyer(self, candidates=None, mode="existing", form=None, existing=None):
        return invoice_buyer_snapshot(self.contact, self.crm,
                                      self.candidates if candidates is None else candidates,
                                      self.form if form is None else form, mode, existing, ["Customer"])

    def test_equal_display_labels_select_exact_role_not_label(self):
        self.assertEqual(self.options[0]["label"], self.options[1]["label"])
        self.assertNotEqual(self.options[0]["id"], self.billing)
        context = invoice_address_context(self.contact, self.candidates, None, None)
        self.assertEqual(self.billing, context["selected_address_id"])
        self.assertEqual(self.billing, self.buyer()["address_id"])

    def test_crm_reorder_keeps_token_and_change_or_removal_invalidates(self):
        reordered = [candidate(0, "billing"), candidate(1, "shipping")]
        self.assertEqual(self.billing, self.buyer(reordered)["address_id"])
        for changed in ([candidate(0, "shipping")],
                        [candidate(0, "billing", "Changed 2")],
                        [candidate(0, "billing", postal="40200")]):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "gespeicherte Rechnungsadresse"):
                self.buyer(changed)

    def test_contact_uuid_reorder_keeps_token_but_replacement_does_not(self):
        self.contact["addresses"] = [{"id": "uuid-a"}, {"id": "uuid-b"}]
        original = [candidate(0, "billing", source="contact"), candidate(1, "billing", source="contact")]
        ids = invoice_address_options(self.contact, original)
        self.assertNotEqual(ids[0]["id"], ids[1]["id"])
        self.contact["addresses"].reverse()
        self.assertEqual(ids[0]["id"], invoice_address_options(self.contact, original)[1]["id"])
        self.contact["addresses"][1]["id"] = "uuid-new"
        self.assertNotIn(ids[0]["id"], [x["id"] for x in invoice_address_options(self.contact, original)])

    def test_cross_contact_and_old_positional_tokens_rejected(self):
        other = {**self.contact, "contact_id": "customer-b"}
        self.assertNotEqual(self.billing, invoice_address_options(other, self.candidates)[1]["id"])
        for value in ("crm-1", "", self.billing):
            with self.subTest(token=value), self.assertRaises(ValueError):
                invoice_buyer_snapshot(other, self.crm, self.candidates,
                                       {**self.form, "address": value}, "existing", None, ["Customer"])

    def test_stale_selection_no_automatic_fallback(self):
        changed = [candidate(0, "billing", "Changed 2")]
        context = invoice_address_context(self.contact, changed, None, self.billing, "existing")
        self.assertEqual("", context["selected_address_id"])
        self.assertEqual("", context["address"])
        self.assertEqual("existing", context["invoice_address_mode"])

    def test_legacy_draft_snapshot_ignores_posted_buyer_and_current_crm(self):
        original = {**self.buyer(), "address_id": "crm-1", "electronic_address": {"scheme": "EM", "id": "old@example.test"}}
        draft = {"status": "draft", "contact_id": self.contact["contact_id"], "buyer": original}
        self.crm["vat_id"] = "new-vat"
        self.contact["fields"]["display_name"] = "New name"
        rebuilt = self.buyer([], "snapshot", {"recipient_contact": "Tamper", "billing_street": "Other 9"}, draft)
        self.assertEqual(original, rebuilt)
        rebuilt["electronic_address"]["id"] = "modified"
        self.assertEqual("old@example.test", original["electronic_address"]["id"])
        context = invoice_address_context(self.contact, [], draft, None)
        self.assertEqual("snapshot", context["invoice_address_mode"])
        self.assertTrue(context["can_keep_buyer_snapshot"])

    def test_snapshot_requires_matching_draft_and_valid_buyer(self):
        draft = {"status": "draft", "contact_id": self.contact["contact_id"], "buyer": self.buyer()}
        for invalid in (None, {**draft, "status": "paid"}, {**draft, "contact_id": "foreign"}, {**draft, "buyer": {}}):
            with self.subTest(draft=invalid), self.assertRaises(ValueError):
                self.buyer(mode="snapshot", existing=invalid)
        updated = self.buyer([candidate(0, "billing", "Changed 2")], "existing",
                             {**self.form, "address": invoice_address_options(self.contact, [candidate(0, "billing", "Changed 2")])[0]["id"]}, draft)
        self.assertEqual("Changed 2", updated["street"])

    def test_manual_and_free_text_remain_deliberately_editable(self):
        manual = self.buyer(mode="manual", form={**self.form, "billing_street": "New 2",
                            "billing_city": "Duisburg", "billing_postal": "47137", "billing_country": "DE"})
        self.assertEqual("New 2", manual["street"])
        self.assertEqual("", manual["address_id"])
        free = self.buyer(mode="free_text", form={**self.form, "billing_free_text": "Other 3\n47137 Duisburg"})
        self.assertEqual("Other 3", free["street"])
        self.assertEqual("free_text", free["address_mode"])

    def test_exact_duplicate_crm_projection_deduplicated(self):
        options = invoice_address_options(self.contact, [candidate(0, "billing"), candidate(1, "billing")])
        self.assertEqual(1, len(options))


class InvoiceAddressTemplateTests(unittest.TestCase):
    def test_exact_selection_and_snapshot_default_render_de_en(self):
        from html.parser import HTMLParser
        from pathlib import Path
        from jinja2 import DictLoader, Environment

        class FormParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.select = ""
                self.selected = {}
                self.disabled = set()

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "select":
                    self.select = attrs.get("name", "")
                if tag == "option" and "selected" in attrs:
                    self.selected.setdefault(self.select, []).append(attrs.get("value"))
                if tag in {"input", "select"} and "disabled" in attrs:
                    self.disabled.add(attrs.get("name"))

            def handle_endtag(self, tag):
                if tag == "select":
                    self.select = ""

        source = (Path(__file__).resolve().parents[1] / "templates/documents/contact_invoice.html").read_text(encoding="utf-8")
        env = Environment(loader=DictLoader({
            "layout.html": "{% block styles %}{% endblock %}{% block header %}{% endblock %}{% block body %}{% endblock %}",
            "documents/nav.html": "", "invoice": source,
        }), autoescape=True)
        env.globals.update(url_for=lambda *args, **kw: "/test", get_flashed_messages=lambda: [],
                           tr=lambda x: x, csrf_token=lambda: "test")
        contact = {"contact_id": "1", "fields": {"display_name": "Customer"}, "addresses": []}
        candidates = [candidate(0, "shipping"), candidate(1, "billing")]
        buyer = {**candidates[1], "address_id": "crm-1", "recipient_type": "private",
                 "contact_name": "Customer", "name": "Customer", "electronic_address": {}}
        draft = {"invoice_id": "draft", "updated_at": "now", "buyer": buyer,
                 "lines": [], "totals": {}, "seller": {}, "service_period": {}, "zugferd": {}}
        for lang in ("de", "en"):
            for saved, requested, mode in [(None, None, None), (draft, None, None), (None, "stale", "existing")]:
                with self.subTest(lang=lang, saved=bool(saved), requested=requested):
                    context = invoice_address_context(contact, candidates, saved, requested, mode)
                    html = env.get_template("invoice").render(
                        g={"language": lang}, contact=contact, crm={}, business={}, draft=saved,
                        recipient={"type": "private", "company": "", "contact": "Customer"},
                        templates=[], company_bank_accounts=[], invoice_units={}, **context)
                    parser = FormParser()
                    parser.feed(html)
                    self.assertEqual([context["invoice_address_mode"]], parser.selected["address_mode"])
                    self.assertEqual([context["selected_address_id"]], parser.selected["address"])
                    if saved:
                        self.assertTrue({"recipient_type", "recipient_company", "recipient_contact",
                                         "buyer_ea_id", "buyer_ea_scheme"} <= parser.disabled)
                        self.assertIn("Keep recipient from saved draft" if lang == "en" else
                                      "Rechnungsempfänger aus Entwurf beibehalten", html)

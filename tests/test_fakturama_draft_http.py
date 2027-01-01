"""Synthetic public HTTP workflow: Work -> customer -> rejected and saved draft."""
from io import BytesIO
import json
from pathlib import Path
import re

from pypdf import PdfReader, PdfWriter
from werkzeug.datastructures import FileStorage, MultiDict

from app import app
from app.business_documents import invoices, save_business_settings, save_template
from app.contact_store import ContactStore
from app.customer_time_account import CustomerTimeAccountStore
from app.customer_time_work_sources import import_work_source, work_candidates
from app.project_store import ProjectStore
from app.todo_store import TodoStore
from tests.http_api_fixture import PublicHttpTestCase


class FakturamaDraftHttpTests(PublicHttpTestCase):
    def test_billable_group_draft_rejected_then_saved_and_found(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        actor = "owner"
        contact = ContactStore(root).upsert({"display_name": "TEST Customer"}, actor)
        path = f"/documents/business/contacts/{contact['contact_id']}/invoice"
        initial = self.client.get(path)
        self.assertEqual(200, initial.status_code)
        self.assertIn("Saving is unavailable until an invoice template is configured", initial.get_data(as_text=True))
        self.assertRegex(initial.get_data(as_text=True), r'value="save_draft"\s+disabled')
        project = ProjectStore(root).create_project({"title": "TEST project"}, actor)
        pid = project["project_id"]
        todos = TodoStore(root)
        todos.migrate_project_tasks([project], actor)
        task = todos.add("TEST support", actor, {"project_id": pid, "list_id": "project-" + pid})
        entry = todos.book_time(task["id"], 15, "TEST private note", actor, "2026-12-31")
        projection = f"/documents/projects/{pid}/billing.json"
        cid = contact["contact_id"]
        other = ContactStore(root).upsert({"display_name": "TEST Other Customer"}, actor)["contact_id"]
        endpoint = f"/documents/business/projects/invoice-candidates.json?project_id={pid}&contact_id={cid}"
        self.assertEqual([], self.client.get(projection).get_json()["lines"])
        self.assertEqual([], self.client.get(endpoint).get_json()["items"])
        todos.update(task["id"], {"status": "completed"}, actor)
        self.assertEqual("TEST support (2026-12-31)",
                         self.client.get(projection).get_json()["lines"][0]["description"])
        # A separate 15-minute service goes into the contract entitlement,
        # never into the billable picker or a competing draft.
        reserved_task = todos.add("TEST Contract support", actor, {"project_id": pid, "list_id": "project-" + pid, "contact_id": cid})
        reserved_entry = todos.book_time(reserved_task["id"], 15, "TEST confidential contract note", actor, "2026-12-31")
        todos.update(reserved_task["id"], {"status": "completed"}, actor)
        ledger = CustomerTimeAccountStore(root)
        ledger.open_period(cid, month="2026-12", allocation="36:00", cadence="15", rollover="initial", expected_entry_count="0", actor=actor)
        selected, = work_candidates(root, cid, "2026-12", actor)
        import_work_source(root, cid, "2026-12", selected["selection"], "TEST covered work", actor)
        self.assertEqual(2145, ledger.periods(cid)[0]["remaining_minutes"])
        todos.update(task["id"], {"contact_id": cid}, actor)
        group = ProjectStore(root).create_time_group(pid, {
            "title": "TEST internal group", "invoice_text": "TEST support on 2026-12-31",
            "hours": "0", "minutes": "15", "entry_ids": [entry["entry_id"]],
        }, actor)
        candidate, = self.client.get(endpoint).get_json()["items"]
        self.assertEqual(group["group_id"], candidate["source_id"])
        self.assertEqual([], self.client.get(endpoint.replace(cid, other)).get_json()["items"])
        self.assertNotIn(reserved_entry["entry_id"], self.client.get(projection).get_data(as_text=True))
        self.assertEqual("HUR", candidate["unit"])
        self.assertEqual("0.25", candidate["quantity"])
        self.assertNotIn("private note", self.client.get(projection).get_data(as_text=True))
        self.assertIn("Create invoice draft", self.client.get(f"/documents/projects/{pid}").get_data(as_text=True))
        chooser = self.client.post("/documents/business/invoices/new", data={
            "contact_id": contact["contact_id"], "project_id": pid,
        }, headers=self._csrf_headers(self.client, f"/documents/business/invoices/new?project_id={pid}"))
        self.assertEqual(302, chooser.status_code)
        self.assertIn(f"project_id={pid}", chooser.location)

        output = BytesIO()
        pdf = PdfWriter()
        for _ in range(3):
            pdf.add_blank_page(width=595, height=842)
        pdf.write(output)
        output.seek(0)
        template = save_template(root, FileStorage(output, filename="TEST-template.pdf"), "TEST template", actor)
        iban = "DE" + str(98 - int("0" * 18 + "131400") % 97).zfill(2) + "0" * 18
        settings = save_business_settings(root, {
            "seller_name": "TEST Issuer", "seller_street": "TEST Street 1",
            "seller_postal": "00000", "seller_city": "TEST City", "seller_country": "DE",
            "seller_iban": iban,
        }, actor)
        text = "TEST support on 31.12.2026\nTEST travel separately documented"
        form = MultiDict({
            "action": "save_draft", "address_mode": "manual", "recipient_type": "private",
            "recipient_contact": "TEST Customer", "billing_street": "TEST Street 2",
            "billing_postal": "00000", "billing_city": "TEST City", "billing_country": "1A",
            "template_id": template["template_id"], "bank_account_id": settings["seller_bank_accounts"][0]["account_id"],
            "issue_date": "2026-12-31", "service_date": "2026-12-31", "currency": "EUR",
            "line_project_id": pid, "line_source_type": "time_group", "line_source_id": candidate["source_id"],
            "line_description": text, "line_quantity": "0.25", "line_unit": "HUR",
            "line_net_price": "40", "line_vat_rate": "19",
        })
        headers = self._csrf_headers(self.client, path)
        rejected = self.client.post(path, data=form, headers=headers)
        self.assertEqual(200, rejected.status_code)
        html = rejected.get_data(as_text=True)
        self.assertIn("Das Land muss als zweistelliger ISO-Code angegeben werden", html)
        retry = json.loads(re.search(r'id="invoice-rejected-form" type="application/json">(.*?)</script>', html, re.S)[1])
        self.assertEqual(text, retry["lines"][0]["line_description"])
        self.assertEqual("TEST Street 2", retry["fields"]["billing_street"])
        self.assertNotIn("_csrf_token", retry["fields"])
        self.assertEqual([], invoices(root))
        form["billing_country"] = "DE"
        for key, invalid in (("line_quantity", "NaN"), ("line_quantity", "0.0004"),
                             ("line_net_price", "Infinity"),
                             ("line_vat_rate", "NaN"), ("line_discount_percent", "sNaN"),
                             ("line_net_price", "1e100")):
            with self.subTest(key=key, invalid=invalid):
                invalid_form = form.copy()
                invalid_form[key] = invalid
                response = self.client.post(path, data=invalid_form, headers=headers)
                self.assertEqual(200, response.status_code)
                payload = json.loads(re.search(r'id="invoice-rejected-form" type="application/json">(.*?)</script>',
                                               response.get_data(as_text=True), re.S)[1])
                self.assertEqual(invalid, payload["lines"][0][key])
                self.assertEqual([], invoices(root))
        overflow = form.copy()
        overflow["line_quantity"] = "1"
        overflow["line_net_price"] = "99999999999999999999999999.99"
        overflow["line_vat_rate"] = "0"
        for key, value in (("line_description", "TEST additional cent"), ("line_quantity", "1"),
                           ("line_net_price", "0.01"), ("line_vat_rate", "0")):
            overflow.add(key, value)
        response = self.client.post(path, data=overflow, headers=headers)
        self.assertEqual(200, response.status_code)
        self.assertIn("invoice total out of range", response.get_data(as_text=True))
        self.assertEqual([], invoices(root))
        # A second incomplete row must never disappear when a valid row is saved.
        for missing_description in ("", "   ", "\r\n\t", None):
            with self.subTest(missing_description=missing_description):
                incomplete = form.copy()
                if missing_description is not None:
                    incomplete.add("line_description", missing_description)
                incomplete.add("line_net_price", "25")
                incomplete.add("line_quantity", "1")
                incomplete.add("line_vat_rate", "19")
                response = self.client.post(path, data=incomplete, headers=headers)
                self.assertEqual(200, response.status_code)
                html = response.get_data(as_text=True)
                self.assertIn("invoice line 2: description is required", html)
                retry = json.loads(re.search(r'id="invoice-rejected-form" type="application/json">(.*?)</script>',
                                             html, re.S)[1])
                self.assertEqual(2, len(retry["lines"]))
                self.assertEqual(text, retry["lines"][0]["line_description"])
                self.assertEqual("25", retry["lines"][1]["line_net_price"])
                self.assertEqual(missing_description or "", retry["lines"][1]["line_description"])
                self.assertEqual([], invoices(root))
        wrong_customer = f"/documents/business/contacts/{other}/invoice"
        denied = self.client.post(wrong_customer, data=form, headers=self._csrf_headers(self.client, wrong_customer))
        self.assertIn("another customer", denied.get_data(as_text=True))
        forged = form.copy()
        forged["line_source_type"] = "time_entry"
        forged["line_source_id"] = reserved_entry["entry_id"]
        denied = self.client.post(path, data=forged, headers=headers)
        self.assertIn("Vertragszeitkonto", denied.get_data(as_text=True))
        self.assertEqual([], invoices(root))
        saved = self.client.post(path, data=form, headers=headers)
        self.assertEqual(302, saved.status_code)
        draft, = invoices(root)
        self.assertEqual("draft", draft["status"])
        self.assertEqual([], self.client.get(endpoint).get_json()["items"])
        duplicate = self.client.post(path, data=form, headers=headers)
        self.assertIn("already been invoiced or reserved", duplicate.get_data(as_text=True))
        self.assertEqual(1, len(invoices(root)))
        self.assertEqual(iban, draft["seller"]["iban"])
        self.assertEqual(("10.00", "1.90", "11.90"), tuple(draft["totals"][k] for k in ("net", "tax", "gross")))
        self.assertEqual(group["group_id"], draft["lines"][0]["project_source_id"])
        self.assertEqual("HUR", draft["lines"][0]["unit"])
        self.assertEqual(text, draft["lines"][0]["description"])
        overview = self.client.get("/documents/business/invoices")
        self.assertIn(draft["invoice_id"], overview.get_data(as_text=True))
        reopened = self.client.get(path + "?invoice_id=" + draft["invoice_id"])
        payload = json.loads(re.search(r'id="invoice-draft-lines" type="application/json">(.*?)</script>',
                                       reopened.get_data(as_text=True), re.S)[1])
        self.assertEqual(text, payload[0]["description"])
        self.assertEqual("HUR", payload[0]["unit"])
        self.assertEqual("0.25", payload[0]["quantity"])
        preview = self.client.get(f"/documents/business/invoices/{draft['invoice_id']}/draft.pdf")
        self.assertEqual(200, preview.status_code)
        extracted = "\n".join(page.extract_text() for page in PdfReader(BytesIO(preview.data)).pages)
        self.assertIn("TEST support on 31.12.2026", extracted)
        self.assertIn("TEST travel separately documented", extracted)
        self.assertNotIn("confidential contract note", extracted)
        self.assertNotIn("private note", extracted)
        self.assertEqual(1, len(invoices(root)))
        self.assertEqual("draft", invoices(root)[0]["status"])
        from app.business_document_generation import invoice
        from app.invoice_draft_archive import draft_revision
        discard_path = f"/documents/business/invoices/{draft['invoice_id']}/discard"
        discarded = self.client.post(discard_path, data={
            "confirm": "discard", "revision": draft_revision(invoice(root, draft["invoice_id"])),
        }, headers=self._csrf_headers(self.client, discard_path))
        self.assertEqual(303, discarded.status_code)
        self.assertEqual([], invoices(root))
        recycled, = self.client.get(endpoint).get_json()["items"]
        self.assertEqual(group["group_id"], recycled["source_id"])
        self.assertEqual([], work_candidates(root, cid, "2026-12", actor))
        self.assertEqual(302, self.client.post(path, data=form, headers=headers).status_code)
        self.assertNotEqual(draft["invoice_id"], invoices(root)[0]["invoice_id"])
        self.assertEqual([], self.client.get(endpoint).get_json()["items"])

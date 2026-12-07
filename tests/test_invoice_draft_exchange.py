"""Authenticated invoice draft export, review and guarded import."""
from __future__ import annotations

import io
import json
import re
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import app
from app.business_document_generation import _cii_xml, _invoice_content_pdf, _invoice_store_path, embed_invoice_xml
from app.business_documents import invoice, save_invoice_draft
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from app.db import get_db
from app.password_security import hash_password
from app.einvoice_release import extract_embedded_cii
from app.invoice_draft_exchange import LINE, MAX_BYTES, export_draft, exchange_form, read_exchange
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_einvoice_phase4 import SELLER, _form


class InvoiceDraftExchangeTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        settings = {**SELLER, "seller_iban": "DE89370400440532013000", "seller_vat_id": "DE123456789"}
        patches = (
            patch("app.business_documents.business_settings", return_value=settings),
            patch("app.business_documents._business_template_choices", return_value=[{"template_id": "test"}]),
            patch("app.business_documents._business_template", return_value={"template_id": "test"}),
        )
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        person = ContactStore(self.root).upsert({"display_name": "Exchange Fixture"}, "owner")
        form = _form()
        form["payment_terms"] = "14 Tage"
        form["issue_date"] = "2026-12-01"
        form["service_date"] = "2026-11-30"
        form["payment_days"] = "14"
        self.row = save_invoice_draft(self.root, person["contact_id"], form, "owner")
        self.base = f"/documents/business/invoices/{self.row['invoice_id']}"
        self.path = _invoice_store_path(self.root, self.row["invoice_id"])
        self.headers = self._csrf_headers(self.client)

    def download(self):
        return self.client.get(self.base + "/draft-exchange.json")

    def review(self, payload):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return self.client.post(self.base + "/draft-exchange/preview",
                                data={"exchange": (io.BytesIO(raw), "draft.json")}, headers=self.headers)

    def confirm(self, token):
        return self.client.post(self.base + "/draft-exchange/confirm",
                                data={"review_token": token}, headers=self.headers)

    def token(self, response):
        self.assertEqual(200, response.status_code, response.data[:1300])
        return re.search(rb'name="review_token" value="([^"]+)"', response.data)[1].decode()

    def test_internal_file_prefills_new_independent_invoice_without_writing(self):
        packaged = self.client.get(self.base + "/draft-exchange.zip")
        self.assertEqual(200, packaged.status_code)
        other_contact = ContactStore(self.root).upsert({"display_name": "Independent Buyer"}, "owner")
        target = f"/documents/business/contacts/{other_contact['contact_id']}/invoice"
        before = self.path.read_bytes()
        files = set(self.path.parent.glob("*.json"))
        form_data = {
            "action": "preview_template",
            "invoice_template": (io.BytesIO(packaged.data), "internal.zip"),
        }
        prepared = self.client.post(target, data=form_data, headers=self.headers)
        self.assertEqual(200, prepared.status_code)
        self.assertEqual("private, no-store", prepared.headers["Cache-Control"])
        self.assertIn(b"Independent Buyer", prepared.data)
        self.assertIn(b'class="alert alert-info" role="status" aria-live="polite"', prepared.data)
        self.assertNotIn(b"Exchange Fixture", prepared.data)
        self.assertNotIn(b'name="action" value="finalize"', prepared.data)
        self.assertNotIn(b"2026-11-30", prepared.data)
        lines = json.loads(re.search(rb'id="invoice-draft-lines" type="application/json">(.*?)</script>',
                                     prepared.data, re.DOTALL)[1])
        self.assertEqual(set(LINE), set(lines[0]))
        self.assertEqual(self.row["lines"][0]["description"], lines[0]["description"])
        self.assertEqual(files, set(self.path.parent.glob("*.json")))
        form = _form()
        form["action"] = "save_draft"
        form.setlist("line_description", [lines[0]["description"]])
        saved = self.client.post(target, data=form, headers=self.headers)
        self.assertEqual(302, saved.status_code)
        new_id = saved.headers["Location"].rsplit("/", 1)[-1]
        self.assertNotEqual(self.row["invoice_id"], new_id)
        new = invoice(self.root, new_id)
        self.assertEqual("draft", new["status"])
        self.assertEqual(other_contact["contact_id"], new["contact_id"])
        self.assertFalse(new.get("document_id"))
        self.assertEqual(before, self.path.read_bytes())

    def test_portable_export_is_line_only_and_rejects_mixed_upload_action(self):
        result = self.client.get(self.base + "/portable-template.json")
        self.assertEqual(200, result.status_code)
        self.assertEqual("private, no-store", result.headers["Cache-Control"])
        self.assertEqual({"format", "positions", "currency"}, set(result.json))
        self.assertNotIn(b"Exchange Fixture", result.data)
        self.assertNotIn(b"DE893704", result.data)
        before = self.path.read_bytes()
        target = f"/documents/business/contacts/{self.row['contact_id']}/invoice"
        for action, invoice_id, code in (("finalize", "", 400), ("preview_template", self.row["invoice_id"], 400)):
            bad = self.client.post(target, data={
                "action": action, "invoice_id": invoice_id,
                "invoice_template": (io.BytesIO(result.data), "template.json"),
            }, headers=self.headers)
            self.assertEqual(code, bad.status_code)
        self.assertEqual(before, self.path.read_bytes())
        in_dollars = {**result.json, "currency": "USD"}
        valid = self.client.post(target, data={
            "action": "preview_template", "invoice_template": (io.BytesIO(json.dumps(in_dollars).encode()), "template.json"),
        }, headers=self.headers)
        self.assertEqual(200, valid.status_code)
        self.assertIn(b'name="currency" value="USD"', valid.data)

    def test_internal_zip_roundtrip_keeps_existing_draft_binding(self):
        def pack(entries):
            result = io.BytesIO()
            with zipfile.ZipFile(result, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name, value in entries:
                    archive.writestr(name, value)
            return result.getvalue()

        before = self.path.read_bytes()
        destination = self.base + "/draft-exchange.zip"
        self.assertIn(destination.encode(), self.client.get(self.base).data)
        response = self.client.get(destination)
        self.assertEqual(200, response.status_code)
        self.assertIn("Intern-Rechnungsentwurf-", response.headers["Content-Disposition"])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(["Rechnungsentwurf.json"], archive.namelist())
            original = archive.read("Rechnungsentwurf.json")
            payload = json.loads(original)
            self.assertEqual(self.download().json, payload)
        self.assertNotIn(b"seller", original)
        self.assertNotIn(b"DE893704", original)
        for members in (
            [("Rechnung.pdf", b"customer package")],
            [("../Rechnungsentwurf.json", original)],
            [("Rechnungsentwurf.json", b"x" * (MAX_BYTES + 1))],
            [("Rechnungsentwurf.json", original), ("sidecar.json", b"{}")],
        ):
            self.assertEqual(422, self.review(pack(members)).status_code)
        self.assertEqual(before, self.path.read_bytes())
        payload["positions"][0]["description"] = "Portable revised line"
        token = self.token(self.review(pack([("Rechnungsentwurf.json", json.dumps(payload))])))
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(302, self.confirm(token).status_code)
        self.assertEqual(409, self.confirm(token).status_code)
        self.assertEqual("Portable revised line", invoice(self.root, self.row["invoice_id"])["lines"][0]["description"])

    def test_shareable_review_pdf_only_for_current_approved_draft(self):
        from pypdf import PdfReader

        route = self.base + "/draft-review"
        pdf_route = route + ".pdf"
        unprepared = self.path.read_bytes()
        self.assertEqual(409, self.client.get(pdf_route).status_code)
        self.assertEqual(403, self.client.post(route, data={"action": "prepare"}).status_code)
        self.assertEqual(unprepared, self.path.read_bytes())
        payload = {"action": "prepare", "revision": self.row["updated_at"]}
        self.assertEqual(302, self.client.post(route, data=payload, headers=self.headers).status_code)
        self.assertEqual(409, self.client.post(route, data=payload, headers=self.headers).status_code)
        row = invoice(self.root, self.row["invoice_id"])
        self.assertEqual("draft", row["status"])
        self.assertFalse(row.get("document_id"))
        self.assertIn(pdf_route.encode(), self.client.get(self.base).data)
        response = self.client.get(pdf_route)
        self.assertEqual(200, response.status_code)
        self.assertIn("attachment;", response.headers["Content-Disposition"])
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        pdf = PdfReader(io.BytesIO(response.data))
        text = pdf.pages[0].extract_text()
        self.assertIn("KEINE RECHNUNG", text)
        self.assertNotIn("DE893704", text)
        self.assertFalse(pdf.attachments)
        self.assertEqual(302, self.client.post(route, headers=self.headers, data={
            "action": "reopen", "revision": row["updated_at"],
        }).status_code)
        self.assertEqual(409, self.client.get(pdf_route).status_code)
        current = invoice(self.root, self.row["invoice_id"])
        self.assertEqual(302, self.client.post(route, headers=self.headers, data={
            "action": "prepare", "revision": current["updated_at"],
        }).status_code)
        token = self.token(self.review(self.download().json))
        self.assertEqual(302, self.confirm(token).status_code)
        self.assertEqual(409, self.client.get(pdf_route).status_code)

    def test_roundtrip_recomputes_tax_and_builds_pdf_and_embedded_invoice_xml(self):
        original_file = self.path.read_bytes()
        detail = self.client.get(self.base)
        self.assertEqual(200, detail.status_code)
        self.assertIn(b'invoice-exchange-file', detail.data)
        self.assertIn((self.base + "/draft-exchange.json").encode(), detail.data)
        response = self.download()
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertIn("attachment;", response.headers["Content-Disposition"])
        payload = response.json
        self.assertEqual(set(LINE) | {"position"}, set(payload["positions"][0]))
        self.assertNotIn(b"seller", response.data)
        self.assertNotIn(b"DE89370400440532013000", response.data)
        payload["positions"][0].update(description="Überarbeitete Beratung", quantity="2", net_unit_price="20")
        payload["header"]["payment_days"] = "21"
        preview = self.review(payload)
        token = self.token(preview)
        self.assertEqual("private, no-store", preview.headers["Cache-Control"])
        self.assertIn("Überarbeitete Beratung".encode(), preview.data)
        self.assertIn(b"47.60", preview.data)
        self.assertEqual(original_file, self.path.read_bytes())
        self.assertEqual(302, self.confirm(token).status_code)
        updated = invoice(self.root, self.row["invoice_id"])
        self.assertEqual("47.60", updated["totals"]["gross"])
        self.assertEqual("2026-12-22", updated["due_date"])
        self.assertEqual(self.row["buyer"], updated["buyer"])
        self.assertEqual(self.row["seller"], updated["seller"])
        self.assertEqual("draft", updated["status"])
        self.assertFalse(updated.get("document_id"))
        self.assertEqual(409, self.confirm(token).status_code)
        # Real renderer and embedder with the reviewed data. This synthetic
        # construction does not replace full PDF/A and validator release gates.
        sample = {**updated, "invoice_number": "2026-0001"}
        xml = _cii_xml(sample)
        hybrid = embed_invoice_xml(_invoice_content_pdf(sample), xml)
        self.assertTrue(hybrid.startswith(b"%PDF-"))
        self.assertEqual(xml, extract_embedded_cii(hybrid))
        self.assertIn(b"47.60", xml)

    def test_wrong_draft_malformed_import_and_csrf_do_not_write(self):
        before = self.path.read_bytes()
        payload = self.download().json
        self.assertEqual(400, self.confirm("tampered").status_code)
        self.assertEqual(422, self.review(b'{"format":"x","format":"y"}').status_code)
        self.assertEqual(422, self.review(b"x" * (MAX_BYTES + 1)).status_code)
        payload["positions"][0]["net_unit_price"] = "NaN"
        self.assertEqual(422, self.review(payload).status_code)
        payload = self.download().json
        payload["invoice_id"] = "different-draft"
        self.assertEqual(409, self.review(payload).status_code)
        token = self.token(self.review(self.download().json))
        unauthorized = self.client.post(self.base + "/draft-exchange/confirm", data={"review_token": token})
        self.assertEqual(403, unauthorized.status_code)
        other_session = app.test_client()
        self._login(other_session, "owner")
        invalid = other_session.post(self.base + "/draft-exchange/confirm",
                                     data={"review_token": token},
                                     headers=self._csrf_headers(other_session))
        self.assertEqual(400, invalid.status_code)
        self.assertEqual(before, self.path.read_bytes())

    def test_preview_conflict_after_another_save_and_after_issued_status(self):
        token = self.token(self.review(self.download().json))
        payload = self.download().json
        payload["header"]["payment_days"] = "24"
        other_form = exchange_form(self.row, read_exchange(json.dumps(payload).encode()))
        save_invoice_draft(self.root, self.row["contact_id"], other_form, "owner", self.row["invoice_id"])
        saved_other = self.path.read_bytes()
        self.assertEqual(409, self.confirm(token).status_code)
        self.assertEqual(saved_other, self.path.read_bytes())
        locked = invoice(self.root, self.row["invoice_id"])
        locked["status"] = "open"
        self.path.write_text(json.dumps(locked))
        self.assertEqual(409, self.download().status_code)
        self.assertEqual(409, self.confirm(token).status_code)

    def test_confirm_rechecks_appointment_billing_after_preview(self):
        calendar = CalendarStore(self.root)
        customer = self.row["contact_id"]
        date_from, date_until = "2026-11-30T10:00", "2026-11-30T11:00"
        event = calendar.add(
            "Wartung", "Technischer Termin", date_from, date_until, customer, "owner",
            metadata={"billable": "1", "billing_net_price": "80"},
        )
        self.assertTrue(event["billing"]["billable"])
        form = exchange_form(self.row, self.download().json)
        form.setlist("line_source_type", ["calendar_event"])
        form.setlist("line_source_id", [event["event_id"]])
        linked = save_invoice_draft(self.root, customer, form, "owner", self.row["invoice_id"])
        self.assertEqual(event["event_id"], linked["lines"][0]["source_id"])

        payload = self.download().json
        self.assertNotIn(event["event_id"], json.dumps(payload))
        payload["positions"][0]["description"] = "Aufwand geprüft"
        accepted = self.token(self.review(payload))
        self.assertEqual(302, self.confirm(accepted).status_code)
        accepted_draft = invoice(self.root, self.row["invoice_id"])
        self.assertEqual(event["event_id"], accepted_draft["lines"][0]["source_id"])

        payload = self.download().json
        payload["positions"][0]["description"] = "Neue Vorschau"
        old = self.token(self.review(payload))
        before = self.path.read_bytes()
        updated = calendar.update(
            event["event_id"], "Wartung", "Technischer Termin", date_from, date_until,
            customer, "owner", "private", "", [], metadata={"billable": "0"},
        )
        self.assertFalse(updated["billing"]["billable"])

        response = self.confirm(old)
        self.assertEqual(409, response.status_code)
        self.assertRegex(response.get_data(as_text=True), r"Abrechnungstermin|billable appointment")
        self.assertEqual(before, self.path.read_bytes())
        self.assertFalse(invoice(self.root, self.row["invoice_id"]).get("document_id"))
        self.assertEqual(422, self.review(payload).status_code)

    def test_another_account_cannot_export_or_confirm(self):
        before = self.path.read_bytes()
        token = self.token(self.review(self.download().json))
        with app.app_context():
            db = get_db()
            db.execute("INSERT INTO user(username,password,is_admin) VALUES (?,?,0)",
                       ("outsider", hash_password("test-only-api-password")))
            db.commit()
        other = app.test_client()
        self._login(other, "outsider")
        self.assertIn(other.get(self.base + "/draft-exchange.json").status_code, {403, 404})
        self.assertIn(other.get(self.base + "/draft-exchange.zip").status_code, {403, 404})
        self.assertIn(other.get(self.base + "/draft-review.pdf").status_code, {403, 404})
        self.assertIn(other.post(self.base + "/draft-review", data={
            "action": "prepare", "revision": self.row["updated_at"],
        }, headers=self._csrf_headers(other)).status_code, {403, 404})
        self.assertIn(other.post(self.base + "/draft-exchange/confirm",
                                 data={"review_token": token},
                                 headers=self._csrf_headers(other)).status_code, {403, 404})
        self.assertEqual(before, self.path.read_bytes())

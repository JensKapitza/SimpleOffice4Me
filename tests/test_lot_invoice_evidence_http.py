"""Private lot report using canonical invoice storage and test-only sources."""

from pathlib import Path
from uuid import uuid4

from bs4 import BeautifulSoup

from app import app
from app.business_document_generation import _invoice_store_path
from app.contact_store import ContactStore
from app.document_store import atomic_json_write
from app.einvoice_snapshot import build_snapshot, write_snapshot
from app.library.lot_labor import LotLabor
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from app.todo_store import TodoStore
from tests.http_api_fixture import PublicHttpTestCase


class LotInvoiceEvidenceHttpTests(PublicHttpTestCase):
    def invoice(self, root, contact_id, number, lot, *, currency="EUR", status="open", freeze=True):
        invoice_id = uuid4().hex
        row = {"invoice_id": invoice_id, "invoice_number": number, "contact_id": contact_id,
               "status": status, "currency": currency, "document_id": "test-invoice-document",
               "issue_date": "2026-11-30", "totals": {"gross": "142.80"},
               "credit_notes": [{"gross": "10.00"}],
               "lines": [{"line_id": 1, "object_id": lot, "net_total": "120.00"},
                         {"line_id": 2, "object_id": str(uuid4()), "net_total": "95.00"}]}
        if freeze:
            row["einvoice_snapshot"] = write_snapshot(root, invoice_id, build_snapshot(row))
        atomic_json_write(_invoice_store_path(root, invoice_id), row)

    def test_exact_frozen_line_and_labor_never_become_final_margin(self):
        root = Path(app.config["DOCUMENT_ROOT"])
        contacts, objects = ContactStore(root), ObjectStore(root)
        lot = objects.create({"name": "Palette", "type": "item"}, "owner")["object_id"]
        other_lot = objects.create({"name": "Leere Kiste", "type": "item"}, "owner")["object_id"]
        visible = contacts.upsert({"display_name": "Sichtbarer Kunde"}, "owner")["contact_id"]
        hidden = contacts.upsert({"display_name": "Privater Kunde"}, "other")["contact_id"]
        self.invoice(root, visible, "SICHTBAR-120", lot)
        self.invoice(root, hidden, "NICHT-FREIGEGEBEN", lot)
        self.invoice(root, visible, "ENTWURF-NICHT-ZAEHLEN", lot, status="draft")
        self.invoice(root, visible, "USD-NICHT-ZAEHLEN", lot, currency="USD")
        self.invoice(root, visible, "NICHT-EINGEFROREN", lot, freeze=False)
        project = str(uuid4())
        todo = TodoStore(root)
        task = todo.add("Sortieren", "owner", {"project_id": project})["id"]
        entry = todo.book_time(task, 60, "", "owner", "2026-11-30")["entry_id"]
        labor = LotLabor(LibraryStore(root), todo, objects)
        labor.confirm(lot, project, task, entry, actor="owner",
                      reviewed=labor.review(project, task, entry, actor="owner"), hourly_cents=3000)
        prefix = "/library/lots/evidence/"
        response = self.client.get(prefix + lot)
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        html = BeautifulSoup(response.data, "html.parser")
        self.assertIn("120,00", html.select_one("#lot-invoiced").text)
        self.assertIn("30,00", html.select_one("#lot-labor").text)
        self.assertIn("Offen", html.select_one("#lot-margin").text)
        self.assertIn("90,00", html.select_one("#lot-known-subtotal").text)
        body = response.get_data(as_text=True)
        for label in ("SICHTBAR-120", "anderer Währung", "nicht geprüft", "nicht auf Position verteilt"):
            self.assertIn(label, body)
        for label in ("95,00", "NICHT-FREIGEGEBEN", "ENTWURF-NICHT-ZAEHLEN"):
            self.assertNotIn(label, body)
        # A known revenue with no labor evidence must never imply zero labor.
        self.invoice(root, visible, "OHNE-ZEITNACHWEIS", other_lot)
        missing = BeautifulSoup(self.client.get(prefix + other_lot).data, "html.parser")
        self.assertIn("120,00", missing.select_one("#lot-invoiced").text)
        self.assertIn("Kein Nachweis", missing.select_one("#lot-labor").text)
        self.assertIn("Nicht verfügbar", missing.select_one("#lot-known-subtotal").text)
        self.assertIn("Offen", missing.select_one("#lot-margin").text)
        self._register(self.client, "viewer-lot-report")
        viewer = app.test_client()
        self._login(viewer, "viewer-lot-report")
        self.assertEqual(403, viewer.get(prefix + lot).status_code)

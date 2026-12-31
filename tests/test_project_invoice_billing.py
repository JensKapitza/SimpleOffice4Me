"""Regression cases for actual Work/VTODO billing sources (synthetic only)."""
from pathlib import Path
import tempfile
import unittest

from werkzeug.datastructures import MultiDict

from app.business_documents import _build_invoice_lines, _invoice_totals, _validate_project_sources, QTY
from app.document_store import CONTROL_DIR, atomic_json_write
from app.project_invoice_billing import billed_sources, invoice_candidates
from app.project_store import ProjectStore
from app.todo_store import TodoStore


class ProjectInvoiceBillingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.actor = "TEST-owner"
        self.store = ProjectStore(self.root)
        self.project = self.store.create_project({"title": "TEST - support"}, self.actor)
        self.pid = self.project["project_id"]
        self.todos = TodoStore(self.root)
        self.todos.migrate_project_tasks([self.project], self.actor)
        self.task = self.todos.add("TEST - remote", self.actor, {
            "project_id": self.pid, "list_id": "project-" + self.pid,
        })
        self.entry = self.todos.book_time(self.task["id"], 15, "TEST - internal only", self.actor, "2026-12-31")

    def complete(self):
        self.todos.update(self.task["id"], {"status": "completed"}, self.actor)

    def candidates(self, actor=None, billed=None):
        return invoice_candidates(self.root, actor or self.actor, billed or set(), QTY)

    def invoice_lines(self, item):
        return _build_invoice_lines(self.root, MultiDict({
            "line_project_id": item["project_id"], "line_source_type": item["source_type"],
            "line_source_id": item["source_id"], "line_description": item["description"],
            "line_quantity": item["quantity"], "line_unit": item["unit"],
            "line_net_price": "40", "line_vat_rate": "19",
        }))

    def test_completed_work_visible_consistently_as_hours_without_private_note(self):
        self.assertEqual([], self.candidates())
        self.complete()
        item, = self.candidates()
        self.assertEqual("TEST - remote (2026-12-31)", item["description"])
        self.assertEqual("0.25", item["quantity"])
        self.assertEqual("HUR", item["unit"])
        self.assertEqual([], self.candidates("TEST-other"))
        lines = self.invoice_lines(item)
        self.assertEqual("HUR", lines[0]["unit"])
        totals = _invoice_totals(lines)
        self.assertEqual(("10.00", "1.90", "11.90"), (totals["net"], totals["tax"], totals["gross"]))
        _validate_project_sources(self.root, {"lines": lines}, self.actor)
        with self.assertRaisesRegex(ValueError, "only appear once"):
            _validate_project_sources(self.root, {"lines": lines * 2}, self.actor)
        with self.assertRaisesRegex(ValueError, "no longer exists"):
            _validate_project_sources(self.root, {"lines": lines}, "TEST-other")

    def test_issued_entry_cannot_be_grouped_again_and_group_hides_constituents(self):
        self.complete()
        item, = self.candidates()
        lines = self.invoice_lines(item)
        issued = {"invoice_id": "TEST-issued", "status": "open", "document_id": "TEST-pdf",
                  "totals": {"gross": "11.90"}, "payments": [], "due_date": "2027-01-15",
                  "lines": lines}
        path = self.root / CONTROL_DIR / "invoices" / "TEST-issued.json"
        atomic_json_write(path, issued)
        group_form = {"title": "TEST-internal", "invoice_text": "TEST-public",
                      "hours": "0", "minutes": "15", "entry_ids": [self.entry["entry_id"]]}
        with self.assertRaisesRegex(ValueError, "already invoiced"):
            self.store.create_time_group(self.pid, group_form, self.actor)
        path.unlink()
        group = self.store.create_time_group(self.pid, group_form, self.actor)
        item, = self.candidates()
        self.assertEqual(group["group_id"], item["source_id"])
        self.assertEqual("TEST-public", item["description"])
        self.assertEqual([], self.candidates("TEST-other"))
        billed = billed_sources(self.root, [issued])
        self.assertEqual([], self.candidates(billed=billed))
        atomic_json_write(path, issued)
        with self.assertRaisesRegex(ValueError, "already been invoiced"):
            _validate_project_sources(self.root, {"lines": self.invoice_lines(item)}, self.actor)

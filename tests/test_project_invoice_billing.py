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


    def test_draft_claim_survives_project_move_and_excludes_only_same_draft(self):
        self.complete()
        item, = self.candidates()
        lines = self.invoice_lines(item)
        path = self.root / CONTROL_DIR / "invoices" / "TEST-draft.json"
        atomic_json_write(path, {"invoice_id": "TEST-draft", "status": "draft", "lines": lines})
        self.assertEqual([], self.candidates())
        _validate_project_sources(self.root, {"invoice_id": "TEST-draft", "lines": lines}, self.actor)
        with self.assertRaisesRegex(ValueError, "reserved"):
            _validate_project_sources(self.root, {"invoice_id": "TEST-other", "lines": lines}, self.actor)
        other = self.store.create_project({"title": "TEST moved work"}, self.actor)
        self.todos.update(self.task["id"], {"project_id": other["project_id"]}, self.actor)
        moved = {**item, "project_id": other["project_id"]}
        self.assertEqual([], self.candidates())
        with self.assertRaisesRegex(ValueError, "reserved"):
            _validate_project_sources(self.root, {"invoice_id": "TEST-other", "lines": self.invoice_lines(moved)}, self.actor)
        path.unlink()
        self.assertEqual(self.entry["entry_id"], self.candidates()[0]["source_id"])

    def test_contact_and_mixed_group_are_checked_by_picker_and_validator(self):
        self.complete()
        self.todos.update(self.task["id"], {"contact_id": "TEST-customer"}, self.actor)
        self.assertEqual([], invoice_candidates(self.root, self.actor, set(), QTY, contact_id="TEST-other"))
        item, = invoice_candidates(self.root, self.actor, set(), QTY, contact_id="TEST-customer")
        with self.assertRaisesRegex(ValueError, "another customer"):
            _validate_project_sources(self.root, {"contact_id": "TEST-other", "lines": self.invoice_lines(item)}, self.actor)
        _validate_project_sources(self.root, {"contact_id": "TEST-customer", "lines": self.invoice_lines(item)}, self.actor)
        other = self.todos.add("TEST other", self.actor, {"project_id": self.pid, "contact_id": "TEST-other"})
        entry = self.todos.book_time(other["id"], 15, "TEST private", self.actor, "2026-12-31")
        self.todos.update(other["id"], {"status": "completed"}, self.actor)
        values = {"title": "TEST mixed group", "invoice_text": "TEST public", "hours": "0", "minutes": "30",
                  "entry_ids": [self.entry["entry_id"], entry["entry_id"]]}
        with self.assertRaisesRegex(ValueError, "verschiedener Kunden"):
            self.store.create_time_group(self.pid, values, self.actor)
        self.assertEqual([], self.store.project(self.pid).get("time_groups", []))
        for cid in ("TEST-customer", "TEST-other"):
            self.assertEqual(1, len(invoice_candidates(self.root, self.actor, set(), QTY, contact_id=cid)))
        # A legacy group can become incompatible through later task reassignment.
        self.todos.update(other["id"], {"contact_id": "TEST-customer"}, self.actor)
        group = self.store.create_time_group(self.pid, values, self.actor)
        item, = invoice_candidates(self.root, self.actor, set(), QTY, contact_id="TEST-customer")
        self.assertEqual(group["group_id"], item["source_id"])
        self.todos.update(other["id"], {"contact_id": "TEST-other"}, self.actor)
        for cid in ("TEST-customer", "TEST-other", ""):
            self.assertEqual([], invoice_candidates(self.root, self.actor, set(), QTY, contact_id=cid))
        self.assertEqual([], self.candidates())
        self.assertEqual(1, self.store.billing_projection(self.pid, self.actor)["incompatible_groups"])
        with self.assertRaisesRegex(ValueError, "another customer"):
            _validate_project_sources(self.root, {"contact_id": "TEST-customer", "lines": self.invoice_lines(item)}, self.actor)

    def test_active_group_remains_bound_after_project_move(self):
        self.complete()
        self.store.create_time_group(self.pid, {"title": "TEST group", "invoice_text": "TEST public",
            "hours": "0", "minutes": "15", "entry_ids": [self.entry["entry_id"]]}, self.actor)
        target = self.store.create_project({"title": "TEST moved work"}, self.actor)
        self.todos.update(self.task["id"], {"project_id": target["project_id"]}, self.actor)
        self.assertEqual([], self.candidates())
        with self.assertRaisesRegex(ValueError, "one active billing group"):
            self.store.create_time_group(target["project_id"], {"title": "TEST group", "invoice_text": "TEST public",
                "hours": "0", "minutes": "15", "entry_ids": [self.entry["entry_id"]]}, self.actor)


    def test_legacy_overlapping_groups_cannot_be_combined_on_invoice(self):
        self.complete()
        group = self.store.create_time_group(self.pid, {"title": "TEST group", "invoice_text": "TEST public",
            "hours": "0", "minutes": "15", "entry_ids": [self.entry["entry_id"]]}, self.actor)
        data = self.store._read()
        project = next(row for row in data["projects"] if row["project_id"] == self.pid)
        project["time_groups"].append({**group, "group_id": "TEST-legacy-overlap"})
        atomic_json_write(self.store.path, data)
        items = self.candidates()
        self.assertEqual(2, len(items))
        lines = [line for item in items for line in self.invoice_lines(item)]
        with self.assertRaisesRegex(ValueError, "only appear once"):
            _validate_project_sources(self.root, {"lines": lines}, self.actor)


    def test_damaged_todo_authority_does_not_restore_stale_legacy_work(self):
        self.complete()
        self.todos.path.write_text("TEST corrupt VTODO", encoding="utf-8")
        from app.customer_time_account import TimeAccountError
        with self.assertRaises(TimeAccountError):
            self.candidates()
        self.assertTrue(self.store.billing_projection(self.pid, self.actor)["reservation_unavailable"])
        result = self.todos.migrate_project_tasks([self.project], self.actor)
        self.assertGreater(result["errors"], 0)
        self.assertEqual("TEST corrupt VTODO", self.todos.path.read_text())

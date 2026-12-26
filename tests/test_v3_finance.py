from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.business_document_generation import _invoice_store_path, invoice
from app.document_store import atomic_json_write
from app.v3_finance import (
    FinanceLifecycleStore,
    finalize_invoice_tracked,
)


class V3FinanceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = FinanceLifecycleStore(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def _write_invoice(
        self,
        invoice_id: str = "invoice-1",
        *,
        status: str = "draft",
        number: str = "DRAFT-2026-0001",
        contact_id: str = "contact-1",
        payments=None,
        credit_notes=None,
    ):
        row = {
            "invoice_id": invoice_id,
            "invoice_number": number,
            "contact_id": contact_id,
            "status": status,
            "issue_date": "2026-09-29",
            "due_date": "2099-12-31",
            "currency": "EUR",
            "totals": {"gross": "100.00"},
            "payments": list(payments or []),
            "credit_notes": list(credit_notes or []),
            "history": [],
        }
        atomic_json_write(_invoice_store_path(self.root, invoice_id), row)
        return row

    def test_offer_to_order_preserves_frozen_predecessor_snapshot(self):
        offer = self.store.create(
            "offer",
            "alice",
            contact_id="c1",
            title="Angebot Server",
            working={"amount": "100.00", "description": "Original"},
        )
        with self.assertRaises(ValueError):
            self.store.convert(offer.lifecycle_id, "order", "alice")

        offer = self.store.transition(offer.lifecycle_id, "final", "alice")
        self.store.transition(offer.lifecycle_id, "sent", "alice")
        offer = self.store.transition(offer.lifecycle_id, "accepted", "alice")
        order = self.store.convert(offer.lifecycle_id, "order", "alice")

        self.assertEqual(offer.lifecycle_id, order.predecessor_id)
        self.assertEqual("Original", order.working["description"])
        self.assertEqual("Original", offer.snapshot["description"])
        with self.assertRaises(ValueError):
            self.store.update_draft(
                offer.lifecycle_id,
                "alice",
                working={"description": "Changed"},
            )

    def test_invalid_state_transition_is_rejected(self):
        row = self.store.create("delivery_note", "alice", title="L1")
        with self.assertRaises(ValueError):
            self.store.transition(row.lifecycle_id, "delivered", "alice")

    def test_invoice_successor_requires_matching_existing_draft(self):
        order = self.store.create(
            "order",
            "alice",
            contact_id="contact-1",
            title="Auftrag",
            working={"amount": "100.00"},
        )
        order = self.store.transition(order.lifecycle_id, "confirmed", "alice")

        with self.assertRaises(ValueError):
            self.store.convert(order.lifecycle_id, "invoice", "alice")

        self._write_invoice("invoice-1", contact_id="contact-1")
        successor = self.store.convert(
            order.lifecycle_id,
            "invoice",
            "alice",
            external_id="invoice-1",
        )
        self.assertEqual("invoice", successor.kind)
        self.assertEqual("invoice-1", successor.external_id)
        self.assertEqual(order.lifecycle_id, successor.predecessor_id)
        self.assertEqual(successor.lifecycle_id, self.store.by_external("invoice", "invoice-1").lifecycle_id)

        self._write_invoice("invoice-2", contact_id="other")
        with self.assertRaises(ValueError):
            self.store.convert(
                order.lifecycle_id,
                "invoice",
                "alice",
                external_id="invoice-2",
            )

    def test_registered_invoice_draft_is_linked_in_place_and_only_once(self):
        order = self.store.create(
            "order", "alice", contact_id="contact-1", project_id="project-1",
            working={"description": "Frozen order"},
        )
        order = self.store.transition(order.lifecycle_id, "confirmed", "alice")
        draft = self._write_invoice("invoice-registered")
        registered = self.store.sync_invoice(draft, "alice")

        successor = self.store.convert(
            order.lifecycle_id, "invoice", "alice", external_id=draft["invoice_id"]
        )
        self.assertEqual(registered.lifecycle_id, successor.lifecycle_id)
        self.assertEqual(order.lifecycle_id, successor.predecessor_id)
        self.assertEqual("project-1", successor.project_id)
        self.assertEqual("Frozen order", successor.working["source_snapshot"]["description"])
        self.assertEqual("Frozen order", successor.snapshot["source_snapshot"]["description"])
        self.assertEqual(3, successor.version)
        self.assertEqual("linked_as_successor", self.store.history(successor.lifecycle_id)[0]["action"])
        self.assertEqual(
            successor.lifecycle_id,
            self.store.convert(order.lifecycle_id, "invoice", "alice", external_id=draft["invoice_id"]).lifecycle_id,
        )

    def test_invoice_successor_requires_a_nonempty_matching_contact(self):
        order = self.store.create("order", "alice", contact_id="")
        order = self.store.transition(order.lifecycle_id, "confirmed", "alice")
        self._write_invoice("invoice-unassigned", contact_id="")
        with self.assertRaisesRegex(ValueError, "contact"):
            self.store.convert(order.lifecycle_id, "invoice", "alice", external_id="invoice-unassigned")

    def test_invoice_draft_cannot_be_linked_to_two_sources_or_during_finalization(self):
        draft = self._write_invoice("invoice-single-owner")
        first = self.store.create("order", "alice", contact_id="contact-1")
        first = self.store.transition(first.lifecycle_id, "confirmed", "alice")
        second = self.store.create("delivery_note", "alice", contact_id="contact-1")
        second = self.store.transition(second.lifecycle_id, "final", "alice")

        self.store.convert(first.lifecycle_id, "invoice", "alice", external_id=draft["invoice_id"])
        with self.assertRaisesRegex(ValueError, "already linked"):
            self.store.convert(second.lifecycle_id, "invoice", "alice", external_id=draft["invoice_id"])

        other_draft = self._write_invoice("invoice-finalizing")
        self.store.attach_invoice(other_draft, "alice")
        self.store.begin_finalization(other_draft, "alice")
        with self.assertRaisesRegex(ValueError, "available draft"):
            self.store.convert(first.lifecycle_id, "invoice", "alice", external_id=other_draft["invoice_id"])

    def test_invoice_draft_with_conflicting_project_cannot_be_linked(self):
        order = self.store.create(
            "order", "alice", contact_id="contact-1", project_id="project-source"
        )
        order = self.store.transition(order.lifecycle_id, "confirmed", "alice")
        draft = self._write_invoice("invoice-project-mismatch")
        self.store.create(
            "invoice", "alice", contact_id="contact-1", project_id="project-other",
            external_id=draft["invoice_id"],
        )
        with self.assertRaisesRegex(ValueError, "another project"):
            self.store.convert(order.lifecycle_id, "invoice", "alice", external_id=draft["invoice_id"])

    def test_parallel_lifecycle_finalization_is_rejected(self):
        row = self._write_invoice()
        lifecycle, first = self.store.begin_finalization(row, "alice")
        self.assertEqual("finalizing", lifecycle.status)
        self.assertEqual("finalizing", first.state)
        with self.assertRaisesRegex(ValueError, "already finalizing"):
            self.store.begin_finalization(row, "bob")

    def test_same_second_attempts_use_audited_start_order_for_recovery(self):
        row = self._write_invoice()
        self.store.attach_invoice(row, "alice")
        with (
            mock.patch("app.v3_finance._now", return_value=1800000000),
            mock.patch("app.v3_finance.uuid.uuid4") as uuid4,
        ):
            uuid4.return_value.hex = "f" * 32
            _, first = self.store.begin_finalization(row, "alice")
            self.store.fail_finalization(first.attempt_id, "alice", error="ValueError")
            uuid4.return_value.hex = "0" * 32
            _, second = self.store.begin_finalization(row, "alice")
            self.assertEqual(first.started_at, second.started_at)
            self.assertEqual(second.attempt_id, self.store.latest_attempt("invoice-1").attempt_id)
            with self.assertRaisesRegex(ValueError, "not stale"):
                self.store.recover_finalization(row, "alice")
            self.assertEqual("finalizing", self.store.attempt(second.attempt_id).state)
            recovered = self.store.recover_finalization(row, "alice", force=True)
            self.assertEqual("draft", recovered.status)
            self.assertEqual("recovered", self.store.attempt(second.attempt_id).state)
            self.assertEqual("failed", self.store.attempt(first.attempt_id).state)

    def test_attempt_order_survives_clock_rollback(self):
        row = self._write_invoice()
        self.store.attach_invoice(row, "alice")
        with mock.patch("app.v3_finance._now", return_value=1800000000):
            _, first = self.store.begin_finalization(row, "alice")
            self.store.fail_finalization(first.attempt_id, "alice", error="ValueError")
        with mock.patch("app.v3_finance._now", return_value=1799999940):
            _, second = self.store.begin_finalization(row, "alice")
            self.assertLess(second.started_at, first.started_at)
            self.assertEqual(second.attempt_id, self.store.latest_attempt("invoice-1").attempt_id)
            with self.assertRaisesRegex(ValueError, "not stale"):
                self.store.recover_finalization(row, "alice")
            self.assertEqual("finalizing", self.store.attempt(second.attempt_id).state)
            self.assertEqual("failed", self.store.attempt(first.attempt_id).state)

    def test_latest_attempt_falls_back_for_legacy_without_start_history(self):
        legacy = self._write_invoice("legacy-invoice")
        lifecycle, attempt = self.store.begin_finalization(legacy, "alice")
        other = self._write_invoice("other-invoice")
        _, other_attempt = self.store.begin_finalization(other, "alice")
        with self.store._db() as db:
            db.execute("DELETE FROM v3_business_history WHERE lifecycle_id=? AND action=?",
                       (lifecycle.lifecycle_id, "finalization_started"))
        self.assertEqual(attempt.attempt_id, self.store.latest_attempt("legacy-invoice").attempt_id)
        self.assertEqual(other_attempt.attempt_id, self.store.latest_attempt("other-invoice").attempt_id)

    def test_stale_or_forced_finalization_can_recover_to_draft(self):
        row = self._write_invoice()
        lifecycle, attempt = self.store.begin_finalization(row, "alice")
        recovered = self.store.recover_finalization(
            row,
            "admin",
            force=True,
        )
        self.assertEqual("draft", recovered.status)
        self.assertEqual(
            "recovered",
            self.store.attempt(attempt.attempt_id).state,
        )

    def test_failed_tracked_finalization_restores_draft_number(self):
        self._write_invoice()

        def failing_finalizer(root, invoice_id, actor):
            current = invoice(root, invoice_id)
            current["invoice_number"] = "2026-0001"
            current["status"] = "draft"
            atomic_json_write(_invoice_store_path(root, invoice_id), current)
            raise ValueError("render failed")

        with mock.patch(
            "app.business_documents.finalize_invoice",
            side_effect=failing_finalizer,
        ):
            with self.assertRaisesRegex(ValueError, "render failed"):
                finalize_invoice_tracked(self.root, "invoice-1", "alice")

        current = invoice(self.root, "invoice-1")
        self.assertEqual("DRAFT-2026-0001", current["invoice_number"])
        lifecycle = self.store.by_external("invoice", "invoice-1")
        self.assertEqual("failed", lifecycle.status)
        attempt = self.store.latest_attempt("invoice-1")
        self.assertEqual("failed", attempt.state)
        self.assertEqual("2026-0001", attempt.reserved_number)
        self.assertEqual("ValueError", attempt.error)
        self.assertNotIn("render failed", attempt.error)

    def test_process_interruption_remains_visible_until_recovery(self):
        self._write_invoice()
        with mock.patch(
            "app.business_documents.finalize_invoice",
            side_effect=KeyboardInterrupt,
        ):
            with self.assertRaises(KeyboardInterrupt):
                finalize_invoice_tracked(self.root, "invoice-1", "alice")

        lifecycle = self.store.by_external("invoice", "invoice-1")
        self.assertEqual("finalizing", lifecycle.status)
        self.assertEqual(
            "finalizing",
            self.store.latest_attempt("invoice-1").state,
        )
        recovered = self.store.recover_finalization(
            invoice(self.root, "invoice-1"),
            "admin",
            force=True,
        )
        self.assertEqual("draft", recovered.status)

    def test_payment_projection_tracks_partial_and_paid(self):
        row = self._write_invoice(
            status="open",
            number="2026-0001",
            payments=[{"amount": "40.00"}],
        )
        partial = self.store.sync_invoice(row, "alice")
        self.assertEqual("partial", partial.status)

        row["payments"] = [{"amount": "100.00"}]
        paid = self.store.sync_invoice(row, "alice")
        self.assertEqual("paid", paid.status)

    def test_full_credit_note_cancels_lifecycle_but_keeps_invoice_reference(self):
        row = self._write_invoice(
            status="open",
            number="2026-0001",
            credit_notes=[
                {
                    "credit_note_id": "credit-1",
                    "gross": "100.00",
                }
            ],
        )
        cancelled = self.store.sync_invoice(row, "alice")
        self.assertEqual("cancelled", cancelled.status)
        self.assertEqual("credit-1", cancelled.correction_id)
        self.assertEqual("invoice-1", cancelled.external_id)
        with self.assertRaises(ValueError):
            self.store.transition(
                cancelled.lifecycle_id,
                "draft",
                "alice",
            )

    def test_final_invoice_cannot_be_cancelled_without_correction_projection(self):
        row = self._write_invoice(status="open", number="2026-0001")
        lifecycle = self.store.sync_invoice(row, "alice")
        self.assertEqual("final", lifecycle.status)
        with self.assertRaises(ValueError):
            self.store.transition(
                lifecycle.lifecycle_id,
                "cancelled",
                "alice",
            )


if __name__ == "__main__":
    unittest.main()

"""An invoice draft must recheck the selected appointment before finalization."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.business_documents import _validate_project_sources, finalize_invoice
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from app.document_store import CONTROL_DIR


class AppointmentInvoiceLifecycleTests(unittest.TestCase):
    def test_inactive_selected_appointment_is_rejected_before_numbering(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            actor = "tester"
            contact = ContactStore(root).upsert({"display_name": "Test contact"}, actor)
            calendar = CalendarStore(root)
            event = calendar.add(
                "Synthetic service", "Synthetic work", "2026-08-10T10:00", "2026-08-10T11:00",
                contact["contact_id"], actor, metadata={"billable": "1"},
            )
            row = {
                "invoice_id": "draft-test", "invoice_number": "DRAFT-test", "status": "draft",
                "contact_id": contact["contact_id"], "history": [], "buyer": {}, "seller": {},
                "lines": [{"source_type": "calendar_event", "source_id": event["event_id"]}],
            }
            path = root / CONTROL_DIR / "invoices" / "draft-test.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(row), encoding="utf-8")
            original = path.read_bytes()
            _validate_project_sources(root, row, actor)
            for status in ("cancelled", "deleted", "moved"):
                with self.subTest(status=status):
                    calendar.set_lifecycle_status(event["event_id"], status, actor)
                    self.assertTrue(calendar.get(event["event_id"], actor)["billing"]["billable"])
                    with (
                        mock.patch("app.business_documents.business_settings", return_value={}),
                        mock.patch("app.business_documents._invoice_number", side_effect=AssertionError("numbering reached")) as number,
                        mock.patch("app.business_documents.stamp_einvoice_snapshot") as snapshot,
                    ):
                        with self.assertRaisesRegex(ValueError, "billable appointment no longer exists"):
                            finalize_invoice(root, row["invoice_id"], actor)
                        number.assert_not_called()
                        snapshot.assert_not_called()
                    self.assertEqual(original, path.read_bytes())
            calendar.set_lifecycle_status(event["event_id"], "active", actor)
            _validate_project_sources(root, row, actor)


if __name__ == "__main__":
    unittest.main()

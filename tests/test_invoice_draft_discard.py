"""Isolated synthetic draft discard: HTTP, source claims, audit and failure paths."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup
from pypdf import PdfWriter
from werkzeug.datastructures import FileStorage, MultiDict

from app import app
from app.business_document_generation import INVOICE_SEQUENCE, _invoice_store_path, invoice
from app.business_documents import invoices, save_business_settings, save_invoice_draft, save_template
from app.contact_store import ContactStore
from app.customer_time_account import CustomerTimeAccountStore, TimeAccountError
from app.customer_time_work_sources import import_work_source, work_candidates
from app.db import get_db
from app.password_security import hash_password
from app.document_store import CONTROL_DIR, DocumentStore, atomic_json_write
from app.invoice_draft_archive import discard_invoice_draft, draft_revision, read_archived_draft
from app.v3_finance import FinanceLifecycleStore, finalize_invoice_tracked, track_invoice_best_effort
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_customer_time_work_sources import MONTH, OPEN, seed_work


class InvoiceDraftDiscardTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        self.cid = ContactStore(self.root).upsert({"display_name": "TEST Customer"}, "owner")["contact_id"]
        self.project, self.task, self.entry = seed_work(self.root, self.cid, "owner")
        self.ledger = CustomerTimeAccountStore(self.root)
        self.ledger.open_period(self.cid, actor="owner", **OPEN)
        output = BytesIO()
        pdf = PdfWriter()
        for _ in range(3):
            pdf.add_blank_page(width=595, height=842)
        pdf.write(output)
        output.seek(0)
        template = save_template(self.root, FileStorage(output, filename="TEST-template.pdf"), "TEST template", "owner")
        iban = "DE" + str(98 - int("0" * 18 + "131400") % 97).zfill(2) + "0" * 18
        settings = save_business_settings(self.root, {
            "seller_name": "TEST Issuer", "seller_street": "TEST Street 1",
            "seller_postal": "00000", "seller_city": "TEST City", "seller_country": "DE",
            "seller_iban": iban,
        }, "owner")
        self.form = MultiDict({
            "address_mode": "manual", "recipient_type": "private",
            "recipient_contact": "TEST Customer", "billing_street": "TEST Street 2",
            "billing_postal": "00000", "billing_city": "TEST City", "billing_country": "DE",
            "template_id": template["template_id"], "bank_account_id": settings["seller_bank_accounts"][0]["account_id"],
            "issue_date": "2026-12-31", "service_date": "2026-12-31", "currency": "EUR",
            "line_project_id": self.project["project_id"], "line_source_type": "time_entry",
            "line_source_id": self.entry["entry_id"], "line_description": "TEST Remote\nTEST multiline",
            "line_quantity": "0.25", "line_unit": "HUR",
            "line_net_price": "40", "line_vat_rate": "19",
        })
        self.row = save_invoice_draft(self.root, self.cid, self.form, "owner")
        self.iid = self.row["invoice_id"]
        self.path = _invoice_store_path(self.root, self.iid)
        self.url = f"/documents/business/invoices/{self.iid}"
        self.archive_url = f"/documents/business/invoices/discarded/{self.iid}"

    def candidates(self):
        return work_candidates(self.root, self.cid, MONTH, "owner")

    def confirm(self):
        return discard_invoice_draft(self.root, self.iid, "owner", draft_revision(self.row))

    def test_explicit_http_discard_and_reuse_in_contract(self):
        self.assertEqual([], self.candidates())
        response = self.client.get(self.url + "/discard")
        self.assertEqual(200, response.status_code)
        soup = BeautifulSoup(response.data, "html.parser")
        revision = soup.select_one('input[name="revision"]')["value"]
        self.assertEqual(draft_revision(self.row), revision)
        self.assertEqual(200, self.client.get(self.url).status_code)
        self.assertEqual(self.row, invoice(self.root, self.iid))
        post = {"confirm": "discard", "revision": revision}
        self.assertEqual(403, self.client.post(self.url + "/discard", data=post).status_code)
        headers = self._csrf_headers(self.client, self.url + "/discard")
        self.assertEqual(400, self.client.post(self.url + "/discard", headers=headers, data={"revision": revision}).status_code)
        self.assertEqual(303, self.client.post(self.url + "/discard", headers=headers,
                                             data={"confirm": "discard", "revision": "ä"}).status_code)
        self.assertEqual(self.row, invoice(self.root, self.iid))
        # A same-revision-clock edit is detected by the content fingerprint.
        changed = dict(self.row, buyer_reference="TEST concurrent edit")
        atomic_json_write(self.path, changed)
        stale = self.client.post(self.url + "/discard", headers=headers, data=post)
        self.assertEqual(303, stale.status_code)
        self.assertEqual(changed, invoice(self.root, self.iid))
        self.assertEqual([], self.candidates())
        post["revision"] = draft_revision(changed)
        sequence = self.root / CONTROL_DIR / INVOICE_SEQUENCE
        before = sequence.read_bytes() if sequence.exists() else None
        response = self.client.post(self.url + "/discard", headers=headers, data=post)
        self.assertEqual(303, response.status_code)
        self.assertTrue(response.location.endswith(self.archive_url))
        self.assertEqual(before, sequence.read_bytes() if sequence.exists() else None)
        archive = read_archived_draft(self.root, self.iid)
        self.assertEqual(changed, archive["original"])
        self.assertEqual("owner", archive["receipt"]["actor"])
        self.assertEqual([], invoices(self.root))
        self.assertEqual(404, self.client.get(self.url).status_code)
        self.assertEqual(404, self.client.get(self.url + "/draft.pdf").status_code)
        self.assertEqual(404, self.client.post(self.url + "/discard", headers=headers, data=post).status_code)
        self.assertNotIn(self.iid, self.client.get("/documents/business/invoices").get_data(as_text=True))
        self.assertNotIn(changed["invoice_number"], self.client.get("/documents/business/invoices?format=csv").get_data(as_text=True))
        self.assertIn(self.iid, self.client.get("/documents/business/invoices/discarded").get_data(as_text=True))
        detail = self.client.get(self.archive_url)
        self.assertEqual(200, detail.status_code)
        self.assertIn("11.90", detail.get_data(as_text=True))
        self.assertIn("TEST multiline", detail.get_data(as_text=True))
        self.assertEqual("private, no-store", detail.headers["Cache-Control"])
        self.assertEqual([], DocumentStore(self.root).list_documents())
        with self.assertRaises(ValueError):
            save_invoice_draft(self.root, self.cid, self.form, "owner", self.iid)
        with self.assertRaises(ValueError):
            finalize_invoice_tracked(self.root, self.iid, "owner")
        candidate, = self.candidates()
        import_work_source(self.root, self.cid, MONTH, candidate["selection"], "TEST reused service", "owner")
        self.assertEqual(2145, self.ledger.periods(self.cid)[0]["remaining_minutes"])
        self.assertEqual([], self.candidates())
        other = app.test_client()
        # Owner-controlled admission, ordinary non-admin principal.
        with app.app_context():
            db = get_db()
            db.execute("INSERT INTO user (username,password,is_admin) VALUES (?,?,0)",
                       ("other", hash_password("test-only-api-password")))
            db.commit()
        self._login(other, "other")
        self.assertIn(other.get(self.archive_url).status_code, (403, 404))
        self.assertNotIn(self.iid, other.get("/documents/business/invoices/discarded").get_data(as_text=True))

    def test_v3_cancellation_and_stale_sync(self):
        finance = FinanceLifecycleStore(self.root)
        tracked = finance.sync_invoice(self.row, "owner")
        self.assertEqual("draft", tracked.status)
        with self.assertRaises(ValueError):
            finance.transition(tracked.lifecycle_id, "cancelled", "owner")
        with self.assertRaises(ValueError):
            finance.transition(tracked.lifecycle_id, "finalizing", "owner")
        archive, sync_ok = self.confirm()
        self.assertTrue(sync_ok)
        self.assertEqual(self.row, archive["original"])
        self.assertEqual("discarded", finance.get(tracked.lifecycle_id).status)
        self.assertEqual("discarded", finance.sync_invoice(self.row, "owner").status)
        track_invoice_best_effort(self.root, self.row, "owner")
        self.assertEqual("discarded", finance.get(tracked.lifecycle_id).status)
        with self.assertRaises(ValueError):
            finance.transition(tracked.lifecycle_id, "finalizing", "owner")
        self.assertIsNone(finance.latest_attempt(self.iid))
        with self.assertRaises(ValueError):
            finance.begin_finalization(self.row, "owner")
        self.assertEqual("discarded", finance.recover_finalization(self.row, "owner", force=True).status)

    def test_finalization_attempt_or_predecessor_cannot_be_discarded(self):
        finance = FinanceLifecycleStore(self.root)
        order = finance.create("order", "owner", contact_id=self.cid, title="TEST order")
        order = finance.transition(order.lifecycle_id, "confirmed", "owner")
        finance.convert(order.lifecycle_id, "invoice", "owner", external_id=self.iid)
        with self.assertRaisesRegex(ValueError, "predecessor"):
            self.confirm()
        finance.begin_finalization(self.row, "owner")
        with self.assertRaisesRegex(ValueError, "finalization"):
            self.confirm()
        self.assertEqual(self.row, invoice(self.root, self.iid))
        self.assertEqual([], self.candidates())

    def test_failure_does_not_unreserve_and_corrupt_archive_fails_closed(self):
        for changed in (dict(self.row, invoice_number="RE-2026-0001"),
                        dict(self.row, status="open"), dict(self.row, history=[{"type": "invoice_created"}])):
            atomic_json_write(self.path, changed)
            with self.assertRaisesRegex(ValueError, "never-finalized"):
                discard_invoice_draft(self.root, self.iid, "owner", draft_revision(changed))
        atomic_json_write(self.path, self.row)
        artifact = self.path.with_suffix(".snapshot.json")
        artifact.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "never-finalized"):
            self.confirm()
        artifact.unlink()
        source = self.root / "TEST-publication.txt"
        source.write_text("TEST document", encoding="utf-8")
        store = DocumentStore(self.root)
        doc = store.scan_and_get_document(source)
        store.set_attribute(doc["document_id"], "invoice_id", self.iid, "owner")
        with self.assertRaisesRegex(ValueError, "document already exists"):
            self.confirm()
        store.set_attribute(doc["document_id"], "invoice_id", "TEST-other-document", "owner")
        with patch("app.invoice_draft_archive.atomic_json_write", side_effect=OSError):
            with self.assertRaises(OSError):
                self.confirm()
        self.assertEqual(self.row, invoice(self.root, self.iid))
        self.assertEqual([], self.candidates())
        archive, _ = self.confirm()
        del archive["receipt"]["revision"]
        atomic_json_write(self.path, archive)
        with self.assertRaises(TimeAccountError):
            self.candidates()

    def test_concurrent_discard_only_once_then_new_draft_reserves_again(self):
        def discard():
            try:
                self.confirm()
                return True
            except (ValueError, RuntimeError):
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([False, True], sorted(pool.map(lambda _: discard(), range(2))))
        self.assertEqual(1, len(self.candidates()))
        new = save_invoice_draft(self.root, self.cid, self.form, "owner")
        self.assertNotEqual(self.iid, new["invoice_id"])
        self.assertEqual([], self.candidates())

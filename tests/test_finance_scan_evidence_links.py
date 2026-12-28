"""Synthetic real PDF/SQLite evidence, with no registered association endpoint."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import shutil
import unittest

from reportlab.pdfgen import canvas

from app import app, db
from app.access_control import has_feature
from app.document_store import DocumentStore
from app.document_transfer_access import transferable
from app.finance_scan_archived_source import ScanSource
from app.finance_scan_batch_archived import AuthorizedScanPage, preview_archived_batch
from app.finance_scan_evidence_links import ReviewedSelection, ScanEvidenceLinks, reviewed_scan_row
from app.finance_scan_profiles import FolderScanProfiles
from app.finance_store import FinanceStore
from app.v2.contracts import LogicalObjectId
from app.v2.storage_runtime import replace_document, storage_for
from app.virtual_filesystem import VirtualFileSystem
from tests.http_api_fixture import PublicHttpTestCase

URL = "/documents/business/bookkeeping/finances/statements/scan-batch"


def statement_pdf(label="Synthetic item"):
    payload = BytesIO()
    writer = canvas.Canvas(payload, pagesize=(400, 600))
    writer.drawString(280, 550, "Seite 1 / 1")
    for y in (380, 330):
        writer.drawString(35, y, "01.11.2026")
        writer.drawString(115, y, label)
        writer.drawString(275, y, "-5,00")
    writer.showPage()
    writer.save()
    return payload.getvalue()


@unittest.skipUnless(shutil.which("pdftotext"), "local Poppler required")
class ScanEvidenceLinksTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.actor = "analyst"
        self._register(self.client, self.actor)
        self.reader = app.test_client()
        self._login(self.reader, self.actor)
        with app.app_context():
            record = db.get_db().execute("SELECT id,auth_version FROM user WHERE username=?", (self.actor,)).fetchone()
        self.owner = f"user:{record['id']}"
        self.auth_version = record["auth_version"]
        self.root = Path(app.config["DOCUMENT_ROOT"])
        self.documents = DocumentStore(self.root)
        self.finance = FinanceStore(self.root)
        self.links = ScanEvidenceLinks(self.finance)
        self.account = self.finance.create_account({"name": "Synthetic account", "currency": "EUR"}, self.actor)["account_id"]
        self.other = self.finance.create_account({"name": "Other own account", "currency": "EUR"}, self.actor)["account_id"]
        self.foreign = self.finance.create_account({"name": "Foreign private", "currency": "EUR"}, "owner")["account_id"]
        self.profiles = FolderScanProfiles(self.root)
        self.target = self.profiles.create_target(self.owner, "Synthetic statement")
        self.profile = self.profiles.save(self.owner, self.target.folder_id, self.target.folder_id, {
            "version": 2, "statement": {"booking_band": [.30, .60],
                "columns": {"date": [.05, .24], "purpose": [.25, .65], "amount": [.67, .91]},
                "folio": [.68, .05, .96, .14]},
        }, expected_version=0)
        doc = self.documents.import_upload(BytesIO(statement_pdf()), "synthetic-statement.pdf", "owner")
        doc = self.documents.move_document(doc["document_id"], "Synthetic finance evidence", "owner")
        self.folder = str(Path(doc["last_path"]).parent)
        with app.app_context():
            VirtualFileSystem(self.root, administrators=("owner",)).set_grants(self.folder, {"owner": "manage", self.actor: "read"}, "owner", inherit=False)
        self.source = ScanSource(doc["document_id"], doc["sha256"], 1)

    def source_current(self, owner, actor, source):
        with app.app_context():
            row = db.get_db().execute("SELECT id,username,is_admin,is_disabled,auth_version FROM user WHERE username=?", (actor,)).fetchone()
            if (not row or owner != f"user:{row['id']}" or row["auth_version"] != self.auth_version
                    or not has_feature(row, "documents") or not has_feature(row, "contacts")):
                return False
            doc = self.documents.get_document(source.document_id)
            if (not transferable(doc) or not VirtualFileSystem.from_store(self.root).allows(actor, doc["last_path"], "read")
                    or doc["sha256"] != source.revision_sha256):
                return False
            storage = storage_for(self.root, actor)
            stat = storage.stat(LogicalObjectId(source.document_id))
            if not stat.ok or stat.value.version != source.revision_sha256:
                return False
            content = BytesIO()
            copied = storage.copy_verified_range_to(stat.value.object_id, content, start=0, length=stat.value.size)
            return copied.ok and copied.value.version == source.revision_sha256 and len(content.getvalue()) == stat.value.size

    def review(self, account=None):
        with app.app_context():
            self.assertTrue(self.source_current(self.owner, self.actor, self.source))
            revision = self.profiles.read(self.owner, self.target.folder_id, self.target.folder_id)
            layout = revision.layout["statement"]
            result = preview_archived_batch(storage_for(self.root, self.actor), [AuthorizedScanPage(
                self.documents.get_document(self.source.document_id), self.source, (account or self.account, "SYN-01", "2026-11", "EUR"))],
                columns=layout["columns"], booking_band=layout["booking_band"], folio_region=layout["folio"], language="de")
        return result, revision

    def selected_row(self, index, account=None):
        result, revision = self.review(account)
        self.assertEqual(2, len(result.pages[0].rows))
        return reviewed_scan_row(result, self.source, index, profile_version=revision.version, profile_digest=revision.digest)

    def current(self, selection):
        if not self.source_current(selection.owner_key, selection.actor, selection.row.source):
            return False
        result, profile = self.review(selection.row.account_id)
        return any(reviewed_scan_row(result, self.source, index, profile_version=profile.version, profile_digest=profile.digest) == selection.row
                   for index in range(len(result.pages[0].rows)))

    def booking(self, ref, *, account=None, actor=None, amount=-500, booking_date="2026-11-01", currency="EUR", iban=""):
        account, actor = account or self.account, actor or self.actor
        batch, _ = self.finance.create_import_batch(account, {"source_type": "csv", "source_name": "synthetic.csv"}, actor)
        tx, _ = self.finance.import_bank_transaction({"account_id": account, "import_batch_id": batch["batch_id"],
            "booking_date": booking_date, "amount_cents": amount, "currency": currency,
            "bank_transaction_id": ref, "purpose": "Synthetic item", "counterparty_iban": iban}, actor)
        return tx["transaction_id"]

    def selection(self, tx, row):
        return ReviewedSelection(self.owner, self.actor, tx, row)

    def money_snapshot(self):
        with self.finance._db() as connection:
            return tuple(tuple(tuple(item) for item in connection.execute(f"SELECT * FROM {table} ORDER BY rowid"))
                         for table in ("finance_bank_transaction", "finance_import_batch", "finance_transaction_match", "finance_entry"))

    def test_existing_http_preview_readonly_then_both_import_orders_explicit_pair(self):
        # Scan row observed BEFORE the first digital booking is created.
        first = self.selected_row(0)
        with self.reader.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        token = self._csrf_headers(self.reader, URL)["X-CSRF-Token"]
        fields = {"_csrf_token": token, "account_id": self.account, "confirmed": "1", "statement": "SYN-01",
                  "month": "2026-11", "profile": f"{self.target.folder_id}:{self.profile.version}:{self.profile.digest}",
                  "source_0": f"{self.source.document_id}:{self.source.revision_sha256}", "page_0": "1"}
        before_preview = self.money_snapshot()
        response = self.reader.post(URL, data=fields)
        self.assertEqual(200, response.status_code)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(before_preview, self.money_snapshot())
        self.assertIn(b"Synthetic item", response.data)
        with self.assertRaises(ValueError):
            self.links.confirm(self.selection("tx-absent", first), confirmed=True, current=self.current)
        tx1 = self.booking("one")
        tx2 = self.booking("two")
        # Other scan row recognized AFTER second existing digital booking.
        second = self.selected_row(1)
        self.assertNotEqual(first.row_numbers, second.row_numbers)
        self.assertEqual(first.amount_cents, second.amount_cents)
        before = self.money_snapshot()
        selected = self.selection(tx1, first)
        with self.assertRaises(PermissionError):
            self.links.confirm(selected, current=self.current)
        link1 = self.links.confirm(selected, confirmed=True, current=self.current)
        restarted = ScanEvidenceLinks(FinanceStore(self.root))
        self.assertEqual(link1, restarted.confirm(selected, confirmed=True, current=self.current))
        with self.assertRaises(ValueError):
            restarted.confirm(self.selection(tx2, first), confirmed=True, current=self.current)
        with self.assertRaises(ValueError):
            restarted.confirm(self.selection(tx1, second), confirmed=True, current=self.current)
        link2 = restarted.confirm(self.selection(tx2, second), confirmed=True, current=self.current)
        self.assertNotEqual(link1.evidence_id, link2.evidence_id)
        self.assertEqual(link1, restarted.get(self.owner, self.actor, tx1, link1.evidence_id, source_current=self.source_current))
        self.assertIsNone(restarted.get(self.owner, self.actor, tx2, link1.evidence_id, source_current=self.source_current))
        self.assertIsNone(restarted.get("user:99", self.actor, tx1, link1.evidence_id, source_current=self.source_current))
        self.assertEqual(before, self.money_snapshot())
        with self.finance._db() as connection:
            self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM finance_scan_evidence_link").fetchone()[0])
            self.assertEqual(2, connection.execute("SELECT COUNT(*) FROM finance_audit WHERE event='scan_evidence_confirmed'").fetchone()[0])

    def test_wrong_account_date_amount_currency_and_revoked_commit(self):
        row = self.selected_row(0)
        candidates = [self.booking("other", account=self.other), self.booking("foreign", account=self.foreign, actor="owner"),
                      self.booking("wrong amount", amount=-501), self.booking("wrong date", booking_date="2026-11-02"),
                      self.booking("wrong currency", currency="USD")]
        for tx in candidates:
            with self.assertRaises(ValueError):
                self.links.confirm(self.selection(tx, row), confirmed=True, current=self.current)
        valid = self.booking("good")
        before = self.money_snapshot()
        calls = iter((True, False))
        with self.assertRaises(PermissionError):
            self.links.confirm(self.selection(valid, row), confirmed=True, current=lambda _: next(calls))
        self.assertEqual(before, self.money_snapshot())
        with self.finance._db() as connection:
            self.assertEqual(0, connection.execute("SELECT COUNT(*) FROM finance_audit WHERE event='scan_evidence_confirmed'").fetchone()[0])

    def test_changed_profile_source_revision_and_real_rights_revocation(self):
        tx1, tx2 = self.booking("one"), self.booking("two")
        first, second = self.selected_row(0), self.selected_row(1)
        link = self.links.confirm(self.selection(tx1, first), confirmed=True, current=self.current)
        # Actual profile revision changed; stale receipt cannot write, and a
        # newly grouped page cannot silently rebind already recorded evidence.
        layout = self.profile.layout
        new_profile = self.profiles.save(self.owner, self.target.folder_id, self.target.folder_id,
            {**layout, "statement": {**layout["statement"], "booking_band": [.29, .60]}}, expected_version=self.profile.version)
        self.assertNotEqual(new_profile.digest, self.profile.digest)
        with self.assertRaises(PermissionError):
            self.links.confirm(self.selection(tx2, second), confirmed=True, current=self.current)
        with self.assertRaises(ValueError):
            self.links.confirm(self.selection(tx2, self.selected_row(1)), confirmed=True, current=self.current)
        with app.app_context():
            VirtualFileSystem(self.root, administrators=("owner",)).set_grants(self.folder, {"owner": "manage"}, "owner", inherit=False)
        self.assertIsNone(self.links.get(self.owner, self.actor, tx1, link.evidence_id, source_current=self.source_current))
        with self.assertRaises(PermissionError):
            self.links.confirm(self.selection(tx2, second), confirmed=True, current=self.current)
        with app.app_context():
            VirtualFileSystem(self.root, administrators=("owner",)).set_grants(self.folder, {"owner": "manage", self.actor: "read"}, "owner", inherit=False)
            replace_document(self.root, "owner", self.source.document_id, statement_pdf("Changed original"), expected_version=self.source.revision_sha256)
        self.assertIsNone(self.links.get(self.owner, self.actor, tx1, link.evidence_id, source_current=self.source_current))
        with self.assertRaises(PermissionError):
            self.links.confirm(self.selection(tx2, second), confirmed=True, current=self.current)

    def test_confirmed_counterparty_and_current_account_session_gates(self):
        first = self.selected_row(0)
        tx = self.booking("known party", iban="DE89370400440532013000")
        selection = self.selection(tx, first)
        with self.assertRaises(ValueError):
            self.links.confirm(replace(selection, confirmed_counterparty_iban="GB82WEST12345698765432"),
                               confirmed=True, current=self.current)
        # Only the trusted explicitly confirmed counterparty value can narrow
        # the association; unverified OCR text never sets this field.
        selection = replace(selection, confirmed_counterparty_iban="DE89370400440532013000")
        link = self.links.confirm(selection, confirmed=True, current=self.current)
        with self.finance._db() as connection:
            connection.execute("UPDATE finance_account SET active=0 WHERE account_id=?", (self.account,))
        self.assertIsNone(self.links.get(self.owner, self.actor, tx, link.evidence_id, source_current=self.source_current))
        with self.assertRaises(ValueError):
            self.links.confirm(selection, confirmed=True, current=self.current)
        with self.finance._db() as connection:
            connection.execute("UPDATE finance_account SET active=1 WHERE account_id=?", (self.account,))
        with app.app_context():
            connection = db.get_db()
            connection.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.actor,))
            connection.commit()
        self.assertIsNone(self.links.get(self.owner, self.actor, tx, link.evidence_id, source_current=self.source_current))
        with self.assertRaises(PermissionError):
            self.links.confirm(selection, confirmed=True, current=self.current)

    def test_untrusted_or_incomplete_rows_do_not_create_review(self):
        result, revision = self.review()
        with self.assertRaises(ValueError):
            reviewed_scan_row(replace(result, scan=replace(result.scan, page_status="missing")), self.source, 0,
                              profile_version=revision.version, profile_digest=revision.digest)
        with self.assertRaises(ValueError):
            reviewed_scan_row(result, self.source, 99, profile_version=revision.version, profile_digest=revision.digest)
        page = result.pages[0]
        ambiguous = replace(result, pages=(replace(page, rows=(page.rows[0], page.rows[0])),))
        with self.assertRaises(ValueError):
            reviewed_scan_row(ambiguous, self.source, 0, profile_version=revision.version, profile_digest=revision.digest)

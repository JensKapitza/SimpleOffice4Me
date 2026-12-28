"""Read exact confirmed PDF evidence and canonical booking, synthetic data only."""
import hashlib
import shutil
import unittest
from unittest.mock import patch

from app import app, db
from app.finance_scan_evidence_read_web import _SLOT
from app.v2.storage_runtime import replace_document
from app.virtual_filesystem import VirtualFileSystem
from tests import test_finance_scan_confirm_http as confirm_fixture


@unittest.skipUnless(shutil.which("pdftotext"), "local Poppler required")
class ScanEvidenceReadHTTPTests(unittest.TestCase):
    def setUp(self):
        self.confirm = confirm_fixture.ScanConfirmHTTPTests()
        self.confirm.setUp()
        self.addCleanup(self.confirm.doCleanups)
        self.base = self.confirm.base
        self.client = self.confirm.client
        self.root_url = self.confirm.url.removesuffix("/statements/scan-batch") + "/transactions/"
        self.original = self.confirm.original.read_bytes()
        self.original_stat = self.confirm.original.stat()
        self.money = self.base.money_snapshot()
        for index, tx in enumerate((self.confirm.tx1, self.confirm.tx2)):
            self.assertEqual(200, self.confirm.confirm(self.confirm.receipt(index, tx)).status_code)
        self.links = {row["transaction_id"]: row for row in self.confirm.links()}

    def source(self, tx):
        return f"{self.root_url}{tx}/sources"

    def direct(self, tx, evidence=None):
        return f"{self.source(tx)}/{evidence or self.links[tx]['evidence_id']}/original"

    def assert_neutral(self, response):
        self.assertIn(response.status_code, (403, 404))
        text = response.get_data(as_text=True)
        for row in self.links.values():
            self.assertNotIn(row["revision_sha256"], text)
            self.assertNotIn(row["document_id"], text)
            self.assertNotIn(row["evidence_id"], text)
        self.assertNotIn("synthetic-statement.pdf", text)
        self.assertNotIn("Synthetic item", text)
        self.assertNotIn("Physical PDF page", text)
        self.assertNotIn("Physische PDF-Seite", text)

    def test_existing_booking_entry_two_same_value_rows_different_link_and_original(self):
        for language, tx, other in (("de", self.confirm.tx1, self.confirm.tx2), ("en", self.confirm.tx2, self.confirm.tx1)):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            detail = self.client.get(f"{self.root_url}{tx}/matches")
            self.assertEqual(200, detail.status_code)
            self.assertIn(self.source(tx), detail.get_data(as_text=True))
            page = self.client.get(self.source(tx))
            self.assertEqual(200, page.status_code)
            self.assertEqual("no-store", page.headers["Cache-Control"])
            result = self.confirm.review.parse(page)
            entries = result.select("[data-scan-evidence]")
            self.assertEqual(1, len(entries))
            self.assertIn("synthetic.csv", page.get_data(as_text=True))
            self.assertIn(self.direct(tx), str(entries[0]))
            self.assertNotIn(self.links[other]["evidence_id"], str(entries[0]))
            self.assertIn(self.links[tx]["revision_sha256"], str(entries[0]))
            self.assertIn(self.links[tx]["row_numbers"][1:-1], entries[0].get_text())
            self.assertNotIn("Synthetic item", entries[0].get_text())
            with self.client.get(self.direct(tx), buffered=False) as original:
                self.assertEqual(200, original.status_code)
                self.assertEqual("application/pdf", original.mimetype)
                self.assertEqual("no-store", original.headers["Cache-Control"])
                self.assertIn("attachment", original.headers["Content-Disposition"])
                self.assertEqual(self.original, original.get_data())
                self.assertEqual(hashlib.sha256(original.get_data()).hexdigest(), self.links[tx]["revision_sha256"])
            self.assert_neutral(self.client.get(self.direct(tx, self.links[other]["evidence_id"])))
        self.assertEqual(self.money, self.base.money_snapshot())
        self.assertEqual(self.original, self.confirm.original.read_bytes())
        self.assertEqual((self.original_stat.st_ino, self.original_stat.st_mtime_ns),
                         (self.confirm.original.stat().st_ino, self.confirm.original.stat().st_mtime_ns))
        self.assertEqual(2, self.confirm.audits())

    def test_foreign_direct_url_and_revoked_source_no_filename_page_or_link(self):
        tx = self.confirm.tx1
        foreign = app.test_client()
        self.base._login(foreign, "owner")
        self.assert_neutral(foreign.get(self.source(tx)))
        self.assert_neutral(foreign.get(self.direct(tx)))
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                self.base.folder, {"owner": "manage"}, "owner", inherit=False)
        denied = self.client.get(self.source(tx))
        self.assertEqual(200, denied.status_code)
        dom = self.confirm.review.parse(denied)
        self.assertFalse(dom.select("[data-scan-evidence]"))
        self.assertNotIn("synthetic-statement.pdf", denied.get_data(as_text=True))
        self.assertNotIn(self.links[tx]["document_id"], denied.get_data(as_text=True))
        self.assertNotIn(self.links[tx]["revision_sha256"], denied.get_data(as_text=True))
        self.assert_neutral(self.client.get(self.direct(tx)))

    def test_replaced_original_and_changed_booking_snapshot_are_unavailable(self):
        tx = self.confirm.tx1
        with app.app_context():
            replace_document(self.base.root, "owner", self.base.source.document_id,
                confirm_fixture.review_fixture.fixture.statement_pdf("Changed original"), expected_version=self.base.source.revision_sha256)
        page = self.client.get(self.source(tx))
        self.assertEqual(200, page.status_code)
        self.assertFalse(self.confirm.review.parse(page).select("[data-scan-evidence]"))
        self.assertNotIn("synthetic-statement.pdf", page.get_data(as_text=True))
        self.assert_neutral(self.client.get(self.direct(tx)))
        # Booking metadata drift is independently fail-closed, even with no PDF read.
        with self.base.finance._db() as conn:
            conn.execute("UPDATE finance_bank_transaction SET purpose='Changed booking' WHERE transaction_id=?", (self.confirm.tx2,))
        with patch("app.finance_scan_evidence_read_web.copy_verified_reader_source") as forbidden:
            denied = self.client.get(self.source(self.confirm.tx2))
            self.assertEqual(200, denied.status_code)
            self.assertFalse(self.confirm.review.parse(denied).select("[data-scan-evidence]"))
            self.assert_neutral(self.client.get(self.direct(self.confirm.tx2)))
            forbidden.assert_not_called()

    def test_source_revocation_during_render_and_direct_copy_never_leaks(self):
        from app.finance_scan_evidence_read_web import render_template, copy_verified_reader_source
        tx = self.confirm.tx1

        def revoke():
            with app.app_context():
                VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                    self.base.folder, {"owner": "manage"}, "owner", inherit=False)

        def render_then_revoke(*args, **kwargs):
            value = render_template(*args, **kwargs)
            revoke()
            return value

        with patch("app.finance_scan_evidence_read_web.render_template", side_effect=render_then_revoke):
            self.assert_neutral(self.client.get(self.source(tx)))
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                self.base.folder, {"owner": "manage", self.base.actor: "read"}, "owner", inherit=False)

        def copy_then_revoke(*args, **kwargs):
            value = copy_verified_reader_source(*args, **kwargs)
            revoke()
            return value

        with patch("app.finance_scan_evidence_read_web.copy_verified_reader_source", side_effect=copy_then_revoke):
            self.assert_neutral(self.client.get(self.direct(tx)))

    def test_no_visible_evidence_final_origin_read_revoke_never_releases_booking(self):
        from app.finance_scan_evidence_read_web import booking_origins

        tx = self.confirm.tx1
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                self.base.folder, {"owner": "manage"}, "owner", inherit=False)
        visible = self.client.get(self.source(tx))
        self.assertEqual(200, visible.status_code)
        self.assertFalse(self.confirm.review.parse(visible).select("[data-scan-evidence]"))
        self.assertIn("synthetic.csv", visible.get_data(as_text=True))
        calls = []

        def revoke_on_final_origin(*args, **kwargs):
            result = booking_origins(*args, **kwargs)
            calls.append(True)
            if len(calls) == 3:
                with app.app_context():
                    conn = db.get_db()
                    conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.base.actor,))
                    conn.commit()
            return result

        with patch("app.finance_scan_evidence_read_web.booking_origins", side_effect=revoke_on_final_origin):
            denied = self.client.get(self.source(tx))
        self.assertEqual(3, len(calls))
        self.assert_neutral(denied)
        self.assertNotIn(tx, denied.get_data(as_text=True))
        self.assertNotIn("synthetic.csv", denied.get_data(as_text=True))
        self.assertEqual("no-store", denied.headers["Cache-Control"])

    def test_response_slot_until_close_and_feature_revoke(self):
        tx = self.confirm.tx1
        response = self.client.get(self.direct(tx), buffered=False)
        self.addCleanup(response.close)
        self.assertEqual(200, response.status_code)
        self.assertFalse(_SLOT.acquire(blocking=False))
        self.assertEqual(503, self.client.get(self.direct(tx)).status_code)
        self.assertEqual(self.original, response.get_data())
        response.close()
        self.assertTrue(_SLOT.acquire(blocking=False))
        _SLOT.release()
        with app.app_context():
            auth = db.get_db()
            user = auth.execute("SELECT id FROM user WHERE username=?", (self.base.actor,)).fetchone()
            auth.execute("INSERT OR REPLACE INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?,?,0,CURRENT_TIMESTAMP)", (user["id"], "documents"))
            auth.commit()
        page = self.client.get(self.source(tx))
        self.assertEqual(200, page.status_code)
        self.assertFalse(self.confirm.review.parse(page).select("[data-scan-evidence]"))
        self.assert_neutral(self.client.get(self.direct(tx)))

    def test_account_snapshot_and_legacy_unbound_links_refuse_without_reading_pdf(self):
        tx1, tx2 = self.confirm.tx1, self.confirm.tx2
        with self.base.finance._db() as conn:
            # Simulate migrated predecessor link whose immutable snapshot is
            # unknown. A GET must never infer or backfill current digests.
            conn.execute("UPDATE finance_scan_evidence_link SET account_digest='',transaction_digest='' WHERE transaction_id=?", (tx1,))
        with patch("app.finance_scan_evidence_read_web.copy_verified_reader_source") as forbidden:
            denied = self.client.get(self.source(tx1))
            self.assertEqual(200, denied.status_code)
            self.assertFalse(self.confirm.review.parse(denied).select("[data-scan-evidence]"))
            self.assert_neutral(self.client.get(self.direct(tx1)))
            forbidden.assert_not_called()
        with self.base.finance._db() as conn:
            stored = conn.execute("SELECT account_digest,transaction_digest FROM finance_scan_evidence_link WHERE transaction_id=?", (tx1,)).fetchone()
            self.assertEqual(("", ""), tuple(stored))
        # A newly and explicitly confirmed exact same pair may repair legacy
        # absence of snapshots, preserving the original association ID.
        self.assertEqual(200, self.confirm.confirm(self.confirm.receipt(0, tx1)).status_code)
        repaired = {row["transaction_id"]: row for row in self.confirm.links()}[tx1]
        self.assertEqual(self.links[tx1]["evidence_id"], repaired["evidence_id"])
        self.assertTrue(repaired["account_digest"] and repaired["transaction_digest"])
        self.assertEqual(2, self.confirm.audits())
        self.assertEqual(1, len(self.confirm.review.parse(self.client.get(self.source(tx1))).select("[data-scan-evidence]")))
        with self.base.finance._db() as conn:
            self.assertEqual(1, conn.execute("SELECT COUNT(*) FROM finance_audit WHERE event='scan_evidence_reconfirmed'").fetchone()[0])
            conn.execute("UPDATE finance_account SET name='Renamed' WHERE account_id=?", (self.base.account,))
        with patch("app.finance_scan_evidence_read_web.copy_verified_reader_source") as forbidden:
            denied = self.client.get(self.source(tx2))
            self.assertEqual(200, denied.status_code)
            self.assertFalse(self.confirm.review.parse(denied).select("[data-scan-evidence]"))
            self.assert_neutral(self.client.get(self.direct(tx2)))
            forbidden.assert_not_called()

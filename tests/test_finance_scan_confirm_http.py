"""Actual authorized single-page evidence link confirmation; synthetic sources only."""
import hashlib
import secrets
import shutil
import sqlite3
import unittest
from unittest.mock import patch

from app import app, db
from app.finance_scan_evidence_links import ScanEvidenceLinks
from app.finance_store import FinanceStore
from app.v2.storage_runtime import replace_document
from app.virtual_filesystem import VirtualFileSystem
from tests import test_finance_scan_review_http as review_fixture


@unittest.skipUnless(shutil.which("pdftotext"), "local Poppler required")
class ScanConfirmHTTPTests(unittest.TestCase):
    def setUp(self):
        self.review = review_fixture.ScanReviewHTTPTests()
        self.review.setUp()
        self.addCleanup(self.review.doCleanups)
        self.base = self.review.base
        self.registry = self.review.registry
        self.client = self.review.client
        self.url = self.review.url
        self.tx1 = self.base.booking("one")
        self.tx2 = self.base.booking("two")
        self.original = self.base.root / self.base.documents.get_document(self.base.source.document_id)["last_path"]

    def receipt(self, index=0, transaction=None):
        compared = self.review.compare(index)
        self.assertEqual(200, compared.status_code)
        result = self.review.review(compared, transaction or self.tx1, review_row=str(index))
        self.assertEqual(200, result.status_code)
        document = self.review.parse(result)
        form = document.select_one("#scan-confirm-link")
        self.assertIsNotNone(form)
        self.assertFalse(form.has_attr("checked"))
        token = document.select_one("#scan-review-receipt")["value"]
        return token

    def confirm(self, token, *, client=None, **changes):
        return (client or self.client).post(self.url, data={
            "source_action": "confirm_link", "_csrf_token": self.review.fields["_csrf_token"],
            "review_token": token, "confirm_link": "1", **changes})

    def links(self):
        with self.base.finance._db() as conn:
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='finance_scan_evidence_link'").fetchone()
            rows = conn.execute("SELECT * FROM finance_scan_evidence_link ORDER BY row_numbers").fetchall() if table else ()
            return tuple(dict(row) for row in rows)

    def audits(self):
        with self.base.finance._db() as conn:
            return conn.execute("SELECT COUNT(*) FROM finance_audit WHERE event='scan_evidence_confirmed'").fetchone()[0]

    def test_explicit_two_equal_rows_idempotency_no_monetary_or_source_mutation(self):
        before = self.base.money_snapshot()
        original = self.original.read_bytes()
        stat = self.original.stat()
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        token = self.receipt()
        self.assertEqual(403, self.confirm(secrets.token_urlsafe(32)).status_code)
        self.assertEqual(400, self.confirm(token, confirm_link="0").status_code)
        self.assertEqual(400, self.confirm(token, review_transaction=self.tx2).status_code)
        self.assertEqual(403, self.confirm(token, _csrf_token="wrong").status_code)
        second_session = app.test_client()
        self.base._login(second_session, self.base.actor)
        csrf = self.base._csrf_headers(second_session, self.url)["X-CSRF-Token"]
        self.assertEqual(403, self.confirm(token, client=second_session, _csrf_token=csrf).status_code)
        self.assertEqual((), self.links())
        result = self.confirm(token)
        self.assertEqual(200, result.status_code)
        self.assertIn(b"Belegzuordnung gespeichert", result.data)
        self.assertEqual(403, self.confirm(token).status_code)
        first = self.links()[0]
        self.assertEqual(self.tx1, first["transaction_id"])
        # A newly and explicitly reviewed duplicate pair is idempotent.
        self.assertEqual(200, self.confirm(self.receipt()).status_code)
        self.assertEqual(first, self.links()[0])
        self.assertEqual(1, self.audits())
        # Distinct physical row cannot silently reuse the same booking.
        self.assertEqual(409, self.confirm(self.receipt(1, self.tx1)).status_code)
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "en"
        result = self.confirm(self.receipt(1, self.tx2))
        self.assertEqual(200, result.status_code)
        self.assertIn(b"Evidence link saved; booking unchanged", result.data)
        self.assertEqual("no-store", result.headers["Cache-Control"])
        all_links = self.links()
        self.assertEqual(2, len(all_links))
        self.assertEqual({self.tx1, self.tx2}, {row["transaction_id"] for row in all_links})
        self.assertEqual(2, len({row["row_numbers"] for row in all_links}))
        self.assertEqual(2, self.audits())
        self.assertEqual(before, self.base.money_snapshot())
        self.assertEqual(original, self.original.read_bytes())
        self.assertEqual((stat.st_ino, stat.st_mtime_ns), (self.original.stat().st_ino, self.original.stat().st_mtime_ns))
        self.assertEqual({hashlib.sha256(original).hexdigest()}, {row["revision_sha256"] for row in all_links})

    def test_saved_link_render_revocation_and_source_change_never_release_or_compensate(self):
        from app.finance_scan_review_web import render_template

        with app.app_context():
            auth_version = db.get_db().execute("SELECT auth_version FROM user WHERE username=?", (self.base.actor,)).fetchone()[0]
        original = self.original.read_bytes()
        before = self.base.money_snapshot()
        for index, tx, change in ((0, self.tx1, "auth"), (1, self.tx2, "source")):
            with self.subTest(change=change):
                token = self.receipt(index, tx)

                def render_then_change(*args, **kwargs):
                    value = render_template(*args, **kwargs)
                    if kwargs.get("link") is not None:
                        if change == "auth":
                            with app.app_context():
                                conn = db.get_db()
                                conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.base.actor,))
                                conn.commit()
                        else:
                            self.original.write_bytes(review_fixture.fixture.statement_pdf("Changed raw original"))
                    return value

                try:
                    with patch("app.finance_scan_review_web.render_template", side_effect=render_then_change):
                        denied = self.confirm(token)
                    self.review._assert_release_denied(denied, tx)
                    self.assertNotIn(b"Evidence link saved; booking unchanged", denied.data)
                    self.assertEqual(index + 1, len(self.links()))
                    self.assertEqual(index + 1, self.audits())
                    self.assertEqual({}, self.registry._pending)
                    self.assertEqual(before, self.base.money_snapshot())
                finally:
                    with app.app_context():
                        conn = db.get_db()
                        conn.execute("UPDATE user SET auth_version=? WHERE username=?", (auth_version, self.base.actor))
                        conn.commit()
                    if change == "source":
                        self.original.write_bytes(original)
                self.assertEqual(403, self.confirm(token).status_code)

    def test_expiry_and_current_revoked_session(self):
        self.registry._clock = lambda: 1.0
        token = self.receipt()
        self.registry._clock = lambda: 301.0
        self.assertEqual(403, self.confirm(token).status_code)
        token = self.receipt()
        with app.app_context():
            auth = db.get_db()
            auth.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.base.actor,))
            auth.commit()
        result = self.confirm(token)
        self.assertNotEqual(200, result.status_code)
        self.assertEqual((), self.links())
        self.assertEqual(0, self.audits())

    def test_replaced_source_and_profile_stale(self):
        token = self.receipt()
        with app.app_context():
            layout = self.base.profile.layout
            changed = self.base.profiles.save(self.base.owner, self.base.target.folder_id, self.base.target.folder_id,
                {**layout, "statement": {**layout["statement"], "booking_band": [.29, .60]}}, expected_version=self.base.profile.version)
        self.assertEqual(403, self.confirm(token).status_code)
        self.review.fields["profile"] = f"{self.base.target.folder_id}:{changed.version}:{changed.digest}"
        token = self.receipt()
        with app.app_context():
            replace_document(self.base.root, "owner", self.base.source.document_id,
                             review_fixture.fixture.statement_pdf("Changed original"), expected_version=self.base.source.revision_sha256)
        self.assertEqual(403, self.confirm(token).status_code)
        self.assertEqual((), self.links())
        self.assertEqual(0, self.audits())

    def test_changed_transaction_after_receipt_consume_before_lock(self):
        token = self.receipt()
        original_confirm = ScanEvidenceLinks.confirm

        def changed(before_store, *args, **kwargs):
            with self.base.finance._db() as conn:
                conn.execute("UPDATE finance_bank_transaction SET purpose='Changed purpose' WHERE transaction_id=?", (self.tx1,))
            return original_confirm(before_store, *args, **kwargs)

        with patch.object(ScanEvidenceLinks, "confirm", changed):
            self.assertEqual(403, self.confirm(token).status_code)
        self.assertEqual((), self.links())
        self.assertEqual(0, self.audits())

    def test_mutation_after_insert_rolls_back_and_no_parse_under_write_lock(self):
        token = self.receipt()
        before = self.base.money_snapshot()
        original_audit = FinanceStore._audit
        from app.finance_scan_review_web import preview_archived_batch
        extraction_calls = []

        def confirm_extraction(*args, **kwargs):
            # Prove this expensive operation happens before any finance writer.
            with sqlite3.connect(self.base.finance.path, timeout=0) as conn:
                conn.execute("BEGIN IMMEDIATE")
            extraction_calls.append(True)
            return preview_archived_batch(*args, **kwargs)

        def raw_change(store, connection, actor, event, entity_type, entity_id, data=None):
            original_audit(store, connection, actor, event, entity_type, entity_id, data)
            if event == "scan_evidence_confirmed":
                # Simulate a raw external mutation, without updating metadata.
                self.original.write_bytes(review_fixture.fixture.statement_pdf("Changed raw original"))

        with patch("app.finance_scan_review_web.preview_archived_batch", side_effect=confirm_extraction), \
                patch.object(FinanceStore, "_audit", raw_change):
            self.assertEqual(403, self.confirm(token).status_code)
        self.assertEqual([True], extraction_calls)
        self.assertEqual((), self.links())
        self.assertEqual(0, self.audits())
        self.assertEqual(before, self.base.money_snapshot())

    def test_acl_revoked_after_receipt_and_nonlocal_commit_refused(self):
        from app.v2.cutover import CutoverState

        token = self.receipt()
        with patch("app.finance_scan_review_web.load_cutover_state", return_value=CutoverState(mode="shadow")):
            self.assertEqual(422, self.confirm(token).status_code)
        self.assertEqual(1, len(self.registry._pending))
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                self.base.folder, {"owner": "manage"}, "owner", inherit=False)
        self.assertEqual(403, self.confirm(token).status_code)
        self.assertEqual((), self.links())
        self.assertEqual(0, self.audits())

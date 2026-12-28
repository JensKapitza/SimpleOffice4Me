"""Read-only real HTTP review, with synthetic existing bookings and PDF rows."""
from io import BytesIO
import shutil
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from reportlab.pdfgen import canvas

from app import app, db
from app.finance_scan_review_receipts import ScanReviewReceipts
from app.v2.storage_runtime import replace_document
from app.virtual_filesystem import VirtualFileSystem
from tests import test_finance_scan_evidence_links as fixture


@unittest.skipUnless(shutil.which("pdftotext"), "local Poppler required")
class ScanReviewHTTPTests(unittest.TestCase):
    def setUp(self):
        self.base = fixture.ScanEvidenceLinksTests()
        self.base.setUp()
        self.addCleanup(self.base.doCleanups)
        self.client = self.base.reader
        self.url = fixture.URL
        self.fields = {"_csrf_token": self.base._csrf_headers(self.client, self.url)["X-CSRF-Token"],
                       "account_id": self.base.account, "confirmed": "1", "statement": "SYN-01",
                       "month": "2026-11", "profile": f"{self.base.target.folder_id}:{self.base.profile.version}:{self.base.profile.digest}",
                       "source_0": f"{self.base.source.document_id}:{self.base.source.revision_sha256}", "page_0": "1"}
        self.registry = ScanReviewReceipts()
        p = patch("app.finance_scan_review_web._RECEIPTS", self.registry)
        p.start()
        self.addCleanup(p.stop)

    def compare(self, index=0, **changes):
        return self.client.post(self.url, data={**self.fields, "source_action": "compare", "review_row": str(index), **changes})

    @staticmethod
    def parse(result):
        return BeautifulSoup(result.data, "html.parser")

    def review(self, comparison, tx, **changes):
        form = self.parse(comparison).select_one("form input[name=review_digest]")
        self.assertIsNotNone(form)
        return self.client.post(self.url, data={**self.fields, "source_action": "review", "review_row": "0",
                                               "review_digest": form["value"], "review_transaction": tx, **changes})

    def test_explicit_same_amount_separate_choices_and_readonly_receipt(self):
        tx1 = self.base.booking("one")
        tx2 = self.base.booking("two")
        foreign = self.base.booking("foreign", account=self.base.foreign, actor="owner")
        wrong = self.base.booking("wrong", amount=-501)
        before = self.base.money_snapshot()
        for language in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            preview = self.client.post(self.url, data=self.fields)
            self.assertEqual(200, preview.status_code)
            controls = self.parse(preview).select("button[name=review_row]")
            self.assertEqual(["0", "1"], [button["value"] for button in controls])
            compared = self.compare()
            self.assertEqual(200, compared.status_code)
            self.assertEqual("no-store", compared.headers["Cache-Control"])
            self.assertEqual("no-referrer", compared.headers["Referrer-Policy"])
            self.assertIn("Synthetic account", compared.get_data(as_text=True))
            self.assertIn("Synthetic item", compared.get_data(as_text=True))
            self.assertIn("SYN-01", compared.get_data(as_text=True))
            options = self.parse(compared).select("input[name=review_transaction]")
            self.assertEqual({tx1, tx2}, {item["value"] for item in options})
            self.assertFalse(any(item.has_attr("checked") for item in options))
            self.assertNotIn(foreign, compared.get_data(as_text=True))
            self.assertNotIn(wrong, compared.get_data(as_text=True))
            self.assertEqual(404, self.review(compared, foreign).status_code)
            result = self.review(compared, tx1) if language == "de" else self.review(
                self.compare(1), tx2, review_row="1")
            self.assertEqual(200, result.status_code)
            receipt = self.parse(result).select_one("#scan-review-receipt")["value"]
            self.assertRegex(receipt, r"^[A-Za-z0-9_-]{43}$")
            self.assertIn(tx1 if language == "de" else tx2, result.get_data(as_text=True))
            # Same amount/date, two physical rows remain distinct and selectable.
            second = self.compare(1)
            self.assertEqual(200, second.status_code)
            self.assertNotEqual(self.parse(compared).select_one("input[name=review_digest]")["value"],
                                self.parse(second).select_one("input[name=review_digest]")["value"])
        self.assertEqual(before, self.base.money_snapshot())
        with self.base.finance._db() as conn:
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='finance_scan_evidence_link'").fetchone())
        self.assertEqual(2, len(self.registry._pending))
        for item in self.registry._pending.values():
            self.assertEqual((self.base.source,), item.target.batch.sources)
            self.assertEqual("SYN-01", item.target.batch.statement)
            self.assertIn(item.target.selection.transaction_id, (tx1, tx2))
        self.assertEqual({tx1, tx2}, {item.target.selection.transaction_id for item in self.registry._pending.values()})
        self.assertEqual(2, len({item.target.selection.row.row_numbers for item in self.registry._pending.values()}))

    def _assert_release_denied(self, response, transaction):
        self.assertIn(response.status_code, (403, 409))
        self.assertEqual("no-store", response.headers["Cache-Control"])
        for value in ("Synthetic account", "Synthetic item", "synthetic-statement.pdf", "SYN-01",
                      self.base.source.document_id, self.base.source.revision_sha256, transaction):
            self.assertNotIn(value, response.get_data(as_text=True))
        self.assertIsNone(self.parse(response).select_one("#scan-review-receipt"))

    def test_comparison_render_revocation_and_candidate_drift_never_release(self):
        from app.finance_scan_review_web import render_template

        tx = self.base.booking("one")
        with app.app_context():
            auth_version = db.get_db().execute("SELECT auth_version FROM user WHERE username=?", (self.base.actor,)).fetchone()[0]
        old = self.base.finance.bank_transaction(tx, self.base.actor)["purpose"]
        for change in ("auth", "candidate", "account"):
            with self.subTest(change=change):
                def render_then_change(*args, **kwargs):
                    value = render_template(*args, **kwargs)
                    if kwargs.get("row") is not None:
                        if change == "auth":
                            with app.app_context():
                                conn = db.get_db()
                                conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.base.actor,))
                                conn.commit()
                        else:
                            with self.base.finance._db() as conn:
                                if change == "candidate":
                                    conn.execute("UPDATE finance_bank_transaction SET purpose='Changed purpose' WHERE transaction_id=?", (tx,))
                                else:
                                    conn.execute("UPDATE finance_account SET name='Changed account' WHERE account_id=?", (self.base.account,))
                    return value

                try:
                    with patch("app.finance_scan_review_web.render_template", side_effect=render_then_change):
                        response = self.compare()
                    self._assert_release_denied(response, tx)
                    self.assertEqual(0, len(self.registry._pending))
                finally:
                    with app.app_context():
                        conn = db.get_db()
                        conn.execute("UPDATE user SET auth_version=? WHERE username=?", (auth_version, self.base.actor))
                        conn.commit()
                    with self.base.finance._db() as conn:
                        conn.execute("UPDATE finance_bank_transaction SET purpose=? WHERE transaction_id=?", (old, tx))
                        conn.execute("UPDATE finance_account SET name='Synthetic account' WHERE account_id=?", (self.base.account,))

    def test_receipt_render_revocation_and_source_drift_never_release(self):
        from app.finance_scan_review_web import render_template

        tx = self.base.booking("one")
        with app.app_context():
            auth_version = db.get_db().execute("SELECT auth_version FROM user WHERE username=?", (self.base.actor,)).fetchone()[0]
        source = self.base.root / self.base.documents.get_document(self.base.source.document_id)["last_path"]
        original = source.read_bytes()
        for change in ("auth", "source", "profile"):
            with self.subTest(change=change):
                compared = self.compare()
                self.assertEqual(200, compared.status_code)

                def render_then_change(*args, **kwargs):
                    value = render_template(*args, **kwargs)
                    if kwargs.get("selected") is not None:
                        if change == "auth":
                            with app.app_context():
                                conn = db.get_db()
                                conn.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.base.actor,))
                                conn.commit()
                        elif change == "source":
                            source.write_bytes(fixture.statement_pdf("Changed raw original"))
                        else:
                            layout = self.base.profile.layout
                            self.base.profiles.save(self.base.owner, self.base.target.folder_id, self.base.target.folder_id,
                                {**layout, "statement": {**layout["statement"], "booking_band": [.29, .60]}},
                                expected_version=self.base.profile.version)
                    return value

                try:
                    with patch("app.finance_scan_review_web.render_template", side_effect=render_then_change):
                        response = self.review(compared, tx)
                    self._assert_release_denied(response, tx)
                    self.assertEqual(0, len(self.registry._pending))  # never-published receipt discarded
                finally:
                    with app.app_context():
                        conn = db.get_db()
                        conn.execute("UPDATE user SET auth_version=? WHERE username=?", (auth_version, self.base.actor))
                        conn.commit()
                    if change == "source":
                        source.write_bytes(original)

    def test_invalid_csrf_stale_row_and_acl_revoke(self):
        tx = self.base.booking("one")
        self.assertEqual(403, self.compare(_csrf_token="wrong").status_code)
        compared = self.compare()
        self.assertEqual(200, compared.status_code)
        self.assertEqual(409, self.review(compared, tx, review_digest="0" * 64).status_code)
        with app.app_context():
            VirtualFileSystem(self.base.root, administrators=("owner",)).set_grants(
                self.base.folder, {"owner": "manage"}, "owner", inherit=False)
        self.assertEqual(404, self.review(compared, tx).status_code)
        self.assertEqual(0, len(self.registry._pending))

    def test_false_single_page_and_replaced_source_never_issue(self):
        tx = self.base.booking("one")
        compared = self.compare()
        self.assertEqual(200, compared.status_code)
        with app.app_context():
            replace_document(self.base.root, "owner", self.base.source.document_id, fixture.statement_pdf("Changed original"),
                             expected_version=self.base.source.revision_sha256)
        self.assertEqual(409, self.review(compared, tx).status_code)
        raw = BytesIO()
        writer = canvas.Canvas(raw, pagesize=(400, 600))
        writer.drawString(280, 550, "Seite 1 / 1")
        writer.drawString(35, 380, "01.11.2026")
        writer.drawString(115, 380, "Synthetic item")
        writer.drawString(275, 380, "-5,00")
        writer.showPage()
        writer.drawString(30, 30, "Unselected second physical page")
        writer.save()
        doc = self.base.documents.import_upload(BytesIO(raw.getvalue()), "false-one.pdf", "owner")
        doc = self.base.documents.move_document(doc["document_id"], self.base.folder, "owner")
        self.assertEqual(422, self.compare(source_0=f"{doc['document_id']}:{doc['sha256']}").status_code)
        self.assertEqual(0, len(self.registry._pending))

    def test_session_current_again_during_receipt(self):
        from app.finance_scan_review_web import preview_archived_batch

        tx = self.base.booking("one")
        compared = self.compare()
        self.assertEqual(200, compared.status_code)
        before = self.base.money_snapshot()

        def revoke_after_reextract(*args, **kwargs):
            value = preview_archived_batch(*args, **kwargs)
            with app.app_context():
                auth = db.get_db()
                auth.execute("UPDATE user SET auth_version=auth_version+1 WHERE username=?", (self.base.actor,))
                auth.commit()
            return value

        with patch("app.finance_scan_review_web.preview_archived_batch", side_effect=revoke_after_reextract):
            denied = self.review(compared, tx)
        self.assertEqual(403, denied.status_code)
        self.assertIsNone(self.parse(denied).select_one("#scan-review-receipt"))
        self.assertEqual(0, len(self.registry._pending))
        self.assertEqual(before, self.base.money_snapshot())

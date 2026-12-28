"""Both actual public import orders, explicit association and original read."""
import hashlib
from io import BytesIO
import shutil
import unittest

from app import app
from tests import test_finance_scan_review_http as review_fixture


@unittest.skipUnless(shutil.which("pdftotext"), "local Poppler required")
class ScanPublicImportOrderHTTPTests(unittest.TestCase):
    def setUp(self):
        self.review = review_fixture.ScanReviewHTTPTests()
        self.review.setUp()
        self.addCleanup(self.review.doCleanups)
        self.base = self.review.base
        self.client = self.review.client
        self.finance_url = self.review.url.removesuffix("/statements/scan-batch")

    def import_csv(self, ref, filename):
        """Actual browser preview/explicit commit, not a direct Store insert."""
        before = self.base.money_snapshot()
        payload = ("Buchungstag;Betrag;Währung;Verwendungszweck;TransaktionsID\n"
                   f"2026-11-01;-5,00;EUR;Synthetic item;{ref}\n").encode()
        response = self.client.post(self.finance_url + "/statements/preview", data={
            "statement": (BytesIO(payload), filename), "account_id": self.base.account,
        }, headers=self.base._csrf_headers(self.client, self.finance_url))
        self.assertEqual(200, response.status_code)
        self.assertEqual(before, self.base.money_snapshot())
        forms = self.review.parse(response).select("form[action$='/statements/commit']")
        self.assertEqual(1, len(forms))
        form = forms[0]
        fields = {item["name"]: item.get("value", "") for item in form.select("input[name]")}
        fields["account_id"] = self.base.account
        committed = self.client.post(form["action"], data=fields,
                                     headers=self.base._csrf_headers(self.client, self.finance_url))
        self.assertEqual(302, committed.status_code)
        rows = [item for item in self.base.finance.bank_transactions(self.base.account, self.base.actor)
                if item["bank_transaction_id"] == ref]
        self.assertEqual(1, len(rows))
        self.assertEqual(-500, rows[0]["amount_cents"])
        return rows[0]["transaction_id"]

    def link(self, transaction, candidates):
        before = self.base.money_snapshot()
        compared = self.review.compare()
        self.assertEqual(200, compared.status_code)
        options = self.review.parse(compared).select("input[name=review_transaction]")
        self.assertEqual(set(candidates), {item["value"] for item in options})
        self.assertFalse(any(item.has_attr("checked") for item in options))
        result = self.review.review(compared, transaction)
        self.assertEqual(200, result.status_code)
        document = self.review.parse(result)
        token = document.select_one("#scan-review-receipt")["value"]
        self.assertFalse(document.select_one("#scan-confirm-link").has_attr("checked"))
        self.assertEqual(before, self.base.money_snapshot())
        form = {"source_action": "confirm_link", "_csrf_token": self.review.fields["_csrf_token"],
                "review_token": token, "confirm_link": "1"}
        saved = self.client.post(self.review.url, data=form)
        self.assertEqual(200, saved.status_code)
        self.assertEqual(403, self.client.post(self.review.url, data=form).status_code)
        self.assertEqual(before, self.base.money_snapshot())
        with self.base.finance._db() as conn:
            link = conn.execute("SELECT * FROM finance_scan_evidence_link WHERE transaction_id=?",
                                (transaction,)).fetchone()
        self.assertIsNotNone(link)
        return dict(link)

    def test_scan_then_digital_and_digital_then_scan_public_paths(self):
        original1 = self.base.documents.get_document(self.base.source.document_id)
        path1 = self.base.root / original1["last_path"]
        raw1, stat1 = path1.read_bytes(), path1.stat()
        empty = self.base.money_snapshot()
        # First original is already archived; no digital booking is created by
        # extraction or comparison until the separate explicit CSV commit.
        self.assertEqual(200, self.client.post(self.review.url, data=self.review.fields).status_code)
        compared = self.review.compare()
        self.assertEqual(200, compared.status_code)
        self.assertFalse(self.review.parse(compared).select("input[name=review_transaction]"))
        self.assertEqual(empty, self.base.money_snapshot())
        tx1 = self.import_csv("SCAN-FIRST", "scan-first.csv")
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "de"
        link1 = self.link(tx1, {tx1})
        self.assertEqual(original1["document_id"], link1["document_id"])
        self.assertEqual(hashlib.sha256(raw1).hexdigest(), link1["revision_sha256"])

        # The second digital transaction is imported before its own distinct
        # PDF original is even created. Same amount/date, distinct technical IDs.
        tx2 = self.import_csv("DIGITAL-FIRST", "digital-first.csv")
        self.assertNotEqual(tx1, tx2)
        doc2 = self.base.documents.import_upload(BytesIO(review_fixture.fixture.statement_pdf("Second synthetic item")),
                                                 "digital-first-original.pdf", "owner")
        doc2 = self.base.documents.move_document(doc2["document_id"], self.base.folder, "owner")
        path2 = self.base.root / doc2["last_path"]
        raw2, stat2 = path2.read_bytes(), path2.stat()
        self.review.fields["source_0"] = f"{doc2['document_id']}:{doc2['sha256']}"
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = "en"
        link2 = self.link(tx2, {tx1, tx2})
        self.assertNotEqual(link1["evidence_id"], link2["evidence_id"])
        self.assertNotEqual(link1["document_id"], link2["document_id"])
        self.assertEqual(doc2["document_id"], link2["document_id"])
        self.assertEqual(hashlib.sha256(raw2).hexdigest(), link2["revision_sha256"])
        money = self.base.money_snapshot()
        rows = self.base.finance.bank_transactions(self.base.account, self.base.actor)
        self.assertEqual({tx1, tx2}, {row["transaction_id"] for row in rows})
        self.assertEqual(-1000, sum(row["amount_cents"] for row in rows))
        self.assertEqual(2, len({row["import_batch_id"] for row in rows}))
        for tx, link, raw, filename in ((tx1, link1, raw1, "scan-first.csv"),
                                         (tx2, link2, raw2, "digital-first.csv")):
            url = f"{self.finance_url}/transactions/{tx}/sources"
            page = self.client.get(url)
            self.assertEqual(200, page.status_code)
            self.assertIn(filename, page.get_data(as_text=True))
            self.assertEqual(1, len(self.review.parse(page).select("[data-scan-evidence]")))
            with self.client.get(f"{url}/{link['evidence_id']}/original", buffered=False) as original:
                self.assertEqual(200, original.status_code)
                self.assertEqual("application/pdf", original.mimetype)
                self.assertEqual(raw, original.get_data())
        self.assertEqual(money, self.base.money_snapshot())
        self.assertEqual(raw1, path1.read_bytes())
        self.assertEqual(raw2, path2.read_bytes())
        self.assertEqual((stat1.st_ino, stat1.st_mtime_ns), (path1.stat().st_ino, path1.stat().st_mtime_ns))
        self.assertEqual((stat2.st_ino, stat2.st_mtime_ns), (path2.stat().st_ino, path2.stat().st_mtime_ns))

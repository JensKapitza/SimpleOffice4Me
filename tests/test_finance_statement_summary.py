"""One owner-scoped summary of known statement-import periods."""
import tempfile
import unittest

from app.finance_store import FinanceStore


class FinanceStatementSummaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = FinanceStore(temporary.name)

    def account(self, name, actor="fixture"):
        return self.store.create_account({"name": name, "kind": "bank"}, actor)["account_id"]

    def statement(self, account, start="", end="", actor="fixture"):
        row, _ = self.store.create_import_batch(account, {
            "source_type": "csv", "period_start": start, "period_end": end
        }, actor)
        return row

    def test_summary_is_by_period_not_upload_order_or_recent_list(self):
        known = self.account("Known")
        older = self.statement(known, "2026-12-01", "2026-12-31")
        tie = self.statement(known, "2026-12-15", "2026-12-31")
        with self.store._db() as db:
            db.execute("UPDATE finance_import_batch SET imported_at=1 WHERE account_id=?", (known,))
        for _ in range(26):
            self.statement(known, "2026-01-01", "2026-01-31")
        self.statement(known)
        self.assertNotIn(tie["batch_id"], {row["batch_id"] for row in self.store.statement_imports(known, "fixture")})
        summary = self.store.statement_period_summaries("fixture")[known]
        self.assertEqual({"state": "known", "period_start": "2026-12-15",
                          "period_end": "2026-12-31", "batch_id": tie["batch_id"]}, summary)
        self.assertNotEqual(older["period_start"], summary["period_start"])

    def test_unknown_none_and_scope_stay_distinct(self):
        unknown = self.account("Unknown")
        empty = self.account("Empty")
        partial = self.account("Partial")
        inactive = self.account("Inactive")
        foreign = self.account("Other", "other")
        self.statement(unknown)
        self.statement(partial, "2026-10-01")
        self.statement(inactive, "2026-10-01", "2026-10-31")
        self.statement(foreign, "2026-12-01", "2026-12-31", actor="other")
        with self.store._db() as db:
            db.execute("UPDATE finance_account SET active=0 WHERE account_id=?", (inactive,))
        self.store.import_bank_transaction({
            "account_id": empty, "booking_date": "2026-12-06", "amount_cents": -100,
            "bank_transaction_id": "digital-only",
        }, "fixture")
        result = self.store.statement_period_summaries("fixture")
        self.assertEqual({unknown, empty, partial}, set(result))
        self.assertEqual({"state": "unknown", "period_start": "", "period_end": "", "batch_id": ""}, result[unknown])
        self.assertEqual(result[unknown], result[partial])
        self.assertEqual({"state": "none", "period_start": "", "period_end": "", "batch_id": ""}, result[empty])
        self.assertEqual({foreign}, set(self.store.statement_period_summaries("other")))

"""Focused checks for conservative sender identity in bank imports."""
import sqlite3
import unittest

from app.finance_duplicates import find_bank_duplicate
from app.finance_schema import known_sender_iban


class FinanceSenderIdentityTests(unittest.TestCase):
    def test_registered_lengths_and_numeric_check_digits(self):
        for value in ("DE36000000000000000000", "NL05ABCD0000000000"):
            with self.subTest(value=value):
                self.assertEqual(value, known_sender_iban(value.lower()))
        for value in (
            "ZZ66000000000000000000",
            "DE3600000000000000000",
            "DE360000000000000000000",
            "DEF7000000000000000000",
            "DE58A00000000000000000",  # mod-97 passes, alphabetic German BBAN
            "DE5700000000000000000A",
        ):
            with self.subTest(value=value):
                self.assertEqual("", known_sender_iban(value))

    def test_reference_queries_keep_account_and_sender_boundaries(self):
        with sqlite3.connect(":memory:") as db:
            db.row_factory = sqlite3.Row
            db.execute(
                "CREATE TABLE finance_bank_transaction("
                "account_id TEXT, end_to_end_id TEXT, mandate_id TEXT, "
                "amount_cents INTEGER, booking_date TEXT, currency TEXT, "
                "counterparty_iban TEXT, transaction_id TEXT, fingerprint TEXT)"
            )
            for field in ("end_to_end_id", "mandate_id"):
                with self.subTest(field=field):
                    db.execute("DELETE FROM finance_bank_transaction")
                    row = dict(account_id="mine", bank_transaction_id="", end_to_end_id="",
                               mandate_id="", amount_cents=1000, booking_date="2026-09-01",
                               currency="EUR", counterparty_iban="DE12500105170648489890",
                               fingerprint="new")
                    row[field] = "reference with ' quote"
                    for account, iban in (("foreign", row["counterparty_iban"]),
                                          ("mine", "DE44500105175407324931")):
                        db.execute("INSERT INTO finance_bank_transaction VALUES (?,?,?,?,?,?,?,?,?)",
                                   (account, row["end_to_end_id"], row["mandate_id"], 1000,
                                    row["booking_date"], "EUR", iban, "old", "old"))
                    self.assertEqual((None, "distinct"), find_bank_duplicate(db, row))
                    db.execute("INSERT INTO finance_bank_transaction VALUES (?,?,?,?,?,?,?,?,?)",
                               ("mine", row["end_to_end_id"], row["mandate_id"], 1000,
                                row["booking_date"], "EUR", "DE58A00000000000000000", "old2", "old2"))
                    self.assertEqual((None, "likely_duplicate"), find_bank_duplicate(db, row))

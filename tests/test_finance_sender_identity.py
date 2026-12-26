"""Focused checks for conservative sender identity in bank imports."""
import sqlite3
import unittest

from app.finance_duplicates import find_bank_duplicate
from app.finance_schema import SCHEMA, bank_raw_json, incoming_duplicate_sender, known_sender_iban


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
            db.executescript(SCHEMA)
            db.execute("PRAGMA foreign_keys=ON")
            for account in ("mine", "foreign"):
                db.execute(
                    "INSERT INTO finance_account(account_id, kind, name, owner, created_at, updated_at) "
                    "VALUES (?, 'bank', ?, 'tester', 0, 0)", (account, account),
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
                        db.execute(
                            "INSERT INTO finance_bank_transaction(account_id,end_to_end_id,mandate_id,"
                            "amount_cents,booking_date,currency,counterparty_iban,transaction_id,fingerprint,created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,0)",
                            (account, row["end_to_end_id"], row["mandate_id"], 1000,
                             row["booking_date"], "EUR", iban, account + "-old", "old"),
                        )
                    self.assertEqual((None, "distinct"), find_bank_duplicate(db, row))
                    db.execute(
                        "INSERT INTO finance_bank_transaction(account_id,end_to_end_id,mandate_id,"
                        "amount_cents,booking_date,currency,counterparty_iban,transaction_id,fingerprint,created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,0)",
                        ("mine", row["end_to_end_id"], row["mandate_id"], 1000,
                         row["booking_date"], "EUR", "DE58A00000000000000000", "old2", "old2"),
                    )
                    self.assertEqual((None, "likely_duplicate"), find_bank_duplicate(db, row))

    def test_csv_sender_uses_same_bounded_evidence_in_preview_and_commit(self):
        sender = "DE12500105170648489890"
        values = dict(amount_cents=1000, counterparty_iban=sender, source_type="csv")
        for raw, expected in (
            ({"Auftraggeber-IBAN": sender}, sender),
            ({"IBAN": sender}, ""),
            ({"Auftraggeber-IBAN": sender, "Z": "a" * 100000}, ""),
            ({"Auftraggeber-IBAN": sender, "Gegenkonto-IBAN": "DE44500105175407324931"}, ""),
        ):
            with self.subTest(expected=expected, keys=tuple(raw)):
                self.assertEqual(expected, incoming_duplicate_sender({**values, "raw": raw}))
                self.assertEqual(expected, incoming_duplicate_sender({**values, "raw_json": bank_raw_json(raw)}))

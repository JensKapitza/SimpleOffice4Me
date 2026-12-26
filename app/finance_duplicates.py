"""Bank-transaction duplicate detection for statement imports.

Extracted from finance_store so both modules stay within the project
file-size limit; behaviour is unchanged.
"""
from __future__ import annotations

import sqlite3
from typing import Any

from .finance_schema import currency, incoming_duplicate_sender, text, transaction_fingerprint


def find_bank_duplicate(db: sqlite3.Connection, row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    account_id = row["account_id"]
    if row["bank_transaction_id"]:
        existing = db.execute("SELECT * FROM finance_bank_transaction WHERE account_id=? AND bank_transaction_id=? ORDER BY created_at LIMIT 1", (account_id, row["bank_transaction_id"])).fetchone()
        if existing:
            return dict(existing), "existing"
    sender = incoming_duplicate_sender(row)
    # Sender identity is decided in Python, not SQL: a persisted raw value
    # can be checksum-invalid, which SQL cannot tell from a known sender.
    # Unknown/invalid on either side stays conservative (warn); only two
    # different checksum-valid senders prove distinct incoming payments.
    for field, query in (
        ("end_to_end_id", "SELECT t.counterparty_iban, t.amount_cents, t.raw_json, t.import_batch_id, b.source_type "
         "FROM finance_bank_transaction t LEFT JOIN finance_import_batch b ON t.import_batch_id=b.batch_id "
         "AND t.account_id=b.account_id "
         "WHERE t.account_id=? AND t.end_to_end_id=? AND t.amount_cents=? AND t.booking_date=? AND t.currency=?"),
        ("mandate_id", "SELECT t.counterparty_iban, t.amount_cents, t.raw_json, t.import_batch_id, b.source_type "
         "FROM finance_bank_transaction t LEFT JOIN finance_import_batch b ON t.import_batch_id=b.batch_id "
         "AND t.account_id=b.account_id "
         "WHERE t.account_id=? AND t.mandate_id=? AND t.amount_cents=? AND t.booking_date=? AND t.currency=?"),
    ):
        if not row[field]:
            continue
        candidates = db.execute(
            query,
            (account_id, row[field], row["amount_cents"], row["booking_date"],
             currency(row.get("currency"))),
        )
        for candidate in candidates:
            persisted = incoming_duplicate_sender(dict(candidate)) if sender else ""
            if not sender or not persisted or persisted == sender:
                return None, "likely_duplicate"
    possible = db.execute("SELECT transaction_id FROM finance_bank_transaction WHERE account_id=? AND fingerprint=? LIMIT 1", (account_id, row["fingerprint"])).fetchone()
    if possible:
        return None, "possible_duplicate"
    # Older MT940 imports swapped field 61 dates and used the value year
    # for the optional booking MMDD. Require the original field prefix as
    # evidence, not just two dates in reverse order. Warn, never merge.
    booking, effective = row.get("booking_date"), row.get("value_date")
    if booking and effective and booking != effective:
        legacy = transaction_fingerprint({
            **row, "booking_date": effective, "value_date": effective[:4] + booking[4:],
        })
        field_prefix = effective[2:].replace("-", "") + booking[5:].replace("-", "")
        possible = db.execute(
            "SELECT transaction_id FROM finance_bank_transaction WHERE account_id=? AND fingerprint=? "
            "AND CASE WHEN json_valid(raw_json) THEN substr(json_extract(raw_json, '$.mt940_61'), 1, 10) END=? LIMIT 1",
            (account_id, legacy, field_prefix),
        ).fetchone()
        if possible:
            return None, "possible_duplicate"
    return None, "distinct"


def preview_bank_transaction_states(store, account_id: str, actor: str, transactions: list[dict[str, Any]]) -> list[str]:
    actor, account_id = store._actor(actor), text(account_id, 100)
    states = []
    # Only earlier rows that commit would insert participate in the preview.
    # Keep the overlay local to this statement; never write preview data.
    seen_ids: set[str] = set()
    seen_fingerprints: set[str] = set()
    seen_references: dict[tuple[str, str, int, str, str], set[str]] = {}
    with store._db() as db:
        db.execute("BEGIN")
        account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (account_id,)).fetchone()
        if not account or str(account["owner"]) != actor:
            raise ValueError("account not found")
        for transaction in transactions:
            row = {**transaction, "account_id": account_id}
            row["fingerprint"] = transaction_fingerprint(row)
            for field in ("bank_transaction_id", "end_to_end_id", "mandate_id"):
                row[field] = text(row.get(field), 300)
            bank_id = row["bank_transaction_id"]
            _, state = find_bank_duplicate(db, row)
            if state == "existing" or (bank_id and bank_id in seen_ids):
                states.append("existing")
                continue
            sender = incoming_duplicate_sender(row)
            reference_keys = [
                (field, row[field], row["amount_cents"], row["booking_date"], currency(row.get("currency")))
                for field in ("end_to_end_id", "mandate_id") if row[field]
            ]
            # Mirror the persisted lookup: unknown senders are conservative,
            # but two different known incoming senders cannot match a reference.
            for key in reference_keys:
                senders = seen_references.setdefault(key, set())
                if senders and (not sender or "" in senders or sender in senders):
                    state = "likely_duplicate"
                senders.add(sender)
            if state == "distinct" and row["fingerprint"] in seen_fingerprints:
                state = "possible_duplicate"
            if bank_id:
                seen_ids.add(bank_id)
            seen_fingerprints.add(row["fingerprint"])
            states.append("new" if state == "distinct" else "possible_duplicate")
    return states

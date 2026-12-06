"""Existing EÜR originals as explicit candidates for owner-only bank matches."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from .eur_store import EurReceiptStore
from .finance_matching import MatchCandidate

SOURCE_TYPE = "eur_receipt"


def eligible_cents(receipt: dict, transaction) -> int:
    amount = int(transaction["amount_cents"])
    expected = "expense" if amount < 0 else "income" if amount > 0 else ""
    if (str(receipt["direction"]) != expected or str(receipt["currency"]) != str(transaction["currency"])
            or receipt["payment_method"] not in {"bank", "card"}):
        return 0
    return int(Decimal(receipt["gross"]) * 100)


def candidates(root: Path, actor: str, transaction: dict, allocated: dict[str, int]) -> list[MatchCandidate]:
    result = []
    for row in EurReceiptStore(root).list(actor):
        amount = eligible_cents(row, transaction) - allocated.get(row["receipt_id"], 0)
        if amount > 0:
            result.append(MatchCandidate(
                source_type=SOURCE_TYPE, source_id=row["receipt_id"], amount_cents=amount,
                due_date=row["payment_date"] or row["receipt_date"],
                counterparty_name=row["party"], reference=row["receipt_number"],
                description=row["party"],
            ))
    return result

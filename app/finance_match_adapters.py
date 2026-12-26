"""Adapters from SimpleOffice domain data to non-destructive finance matches."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .business_documents import invoice_state, invoices
from .finance_matching import MatchCandidate, propose_matches
from .finance_schema import confirmed_csv_counterparty_iban
from .finance_store import FinanceStore
from .finance_eur_receipts import SOURCE_TYPE as EUR_RECEIPT_SOURCE, candidates as eur_receipt_candidates, confirmed_receipt_labels
from .euer_store import EuerStore
from .rental_billing import RentalBillingStore
from .contact_store import ContactStore


def _cents(value: Any) -> int:
    try:
        return int((Decimal(str(value or "0")) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return 0


def invoice_candidates(root: Path, actor: str) -> list[MatchCandidate]:
    contacts = ContactStore(root)
    result: list[MatchCandidate] = []
    for row in invoices(root):
        contact_id = str(row.get("contact_id", ""))
        if not contact_id:
            continue
        try:
            contact = contacts.get(contact_id, actor=actor)
        except ValueError:
            continue
        if not contacts.can_manage_contact(contact, actor):
            continue
        state = invoice_state(row)
        if state.get("status") in {"draft", "paid", "cancelled", "written_off"}:
            continue
        outstanding = _cents(state.get("outstanding", row.get("totals", {}).get("gross", "0")))
        if outstanding <= 0:
            continue
        buyer = row.get("buyer", {}) if isinstance(row.get("buyer"), dict) else {}
        result.append(MatchCandidate(
            source_type="invoice",
            source_id=str(row.get("invoice_id", "")),
            amount_cents=outstanding,
            due_date=str(row.get("due_date", "")),
            counterparty_name=str(buyer.get("name") or buyer.get("company") or ""),
            reference=str(row.get("invoice_number", "")),
            description=f"Rechnung {row.get('invoice_number', '')}",
        ))
    return result


def obligation_candidates(store: FinanceStore, actor: str) -> list[MatchCandidate]:
    return [
        MatchCandidate(
            source_type="contract",
            source_id=str(row["obligation_id"]),
            amount_cents=int(row["amount_cents"]),
            due_date="",
            counterparty_name=str(row.get("counterparty_name", "")),
            counterparty_iban=str(row.get("counterparty_iban", "")),
            reference=str(row.get("reference", "")),
            description=str(row.get("name", "")),
        )
        for row in store.obligations(actor)
    ]



def receipt_candidates(root: Path, actor: str) -> list[MatchCandidate]:
    result: list[MatchCandidate] = []
    for row in EuerStore(root).bookings(actor=actor):
        amount = _cents(row.get("gross", "0"))
        if amount <= 0:
            continue
        result.append(MatchCandidate(
            source_type="receipt", source_id=str(row.get("booking_id", "")),
            amount_cents=amount, due_date=str(row.get("booking_date", "")),
            reference=str(row.get("reference", "")), description=str(row.get("description", "")),
        ))
    return result


def rental_candidates(root: Path, actor: str) -> list[MatchCandidate]:
    result: list[MatchCandidate] = []
    rental = RentalBillingStore(root)
    contacts = ContactStore(root)
    for row in rental.ledger():
        contact_id = str(row.get("contact_id", ""))
        try:
            # ContactStore enforces the same sharing ACL used by the contact UI.
            contact = contacts.get(contact_id, actor=actor)
        except ValueError:
            continue
        amount = _cents(row.get("amount", "0"))
        if amount == 0:
            continue
        fields = contact.get("fields", {}) if isinstance(contact, dict) else {}
        name = str(fields.get("display_name") or fields.get("company") or "")
        result.append(MatchCandidate(
            source_type="rental", source_id=str(row.get("ledger_id", "")),
            amount_cents=abs(amount), due_date=str(row.get("booked_on", "")),
            counterparty_name=name, reference=str(row.get("note", "")),
            description=f"Mietkonto {row.get('kind', '')} {row.get('note', '')}".strip(),
        ))
    return result


def confirmed_match_details(root: Path, actor: str, rows: list[dict[str, Any]],
                            include_eur_receipts: bool) -> list[dict[str, Any]]:
    labels = confirmed_receipt_labels(root, actor, rows) if include_eur_receipts else {}
    return [
        {**row, "receipt_label": labels.get(row["source_id"])}
        if row["source_type"] == EUR_RECEIPT_SOURCE else row
        for row in rows
    ]


def proposals_for_transaction(root: Path, store: FinanceStore, transaction_id: str, actor: str, *, limit: int = 12, include_eur_receipts: bool = True) -> list[dict[str, Any]]:
    transaction = store.bank_transaction(transaction_id, actor)
    batch_id = transaction.get("import_batch_id")
    if batch_id and transaction.get("counterparty_iban"):
        origins = store.booking_import_origins(transaction["account_id"], actor, {batch_id})
        origin = origins.get(batch_id)
        if not origin or (
            origin["source_type"] == "csv" and not confirmed_csv_counterparty_iban(transaction)
        ):
            # A proposal may use the amount and reference, but not an unproven
            # counterparty account. Do not change the original row/fingerprint.
            transaction = {**transaction, "counterparty_iban": ""}
    allocated: dict[str, int] = {}
    for match in store.eur_receipt_matches(actor) if include_eur_receipts else []:
        key = match["source_id"]
        allocated[key] = allocated.get(key, 0) + match["allocated_cents"]
    eur = ({item.source_id: item for item in eur_receipt_candidates(root, actor, transaction, allocated)}
           if include_eur_receipts else {})
    remaining = store.transaction_match_allocation(transaction_id, actor)["remaining_cents"] if eur else 0
    confirmed = {item["source_id"] for item in store.transaction_matches(transaction_id, actor)
                 if item["source_type"] == EUR_RECEIPT_SOURCE} if eur else set()
    candidates = (
        invoice_candidates(root, actor)
        + obligation_candidates(store, actor)
        + receipt_candidates(root, actor)
        + rental_candidates(root, actor)
        + [item for key, item in eur.items() if remaining and key not in confirmed]
    )
    result = []
    for item in propose_matches(transaction, candidates, limit=limit):
        proposal = item.as_dict()
        if item.source_type == EUR_RECEIPT_SOURCE:
            receipt = eur[item.source_id]
            cents = min(remaining, receipt.amount_cents)
            proposal.update(label=receipt.counterparty_name, receipt_number=receipt.reference,
                            suggested_amount=f"{cents // 100}.{cents % 100:02d}")
        result.append(proposal)
    return result

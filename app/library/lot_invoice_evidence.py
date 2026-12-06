"""Read-only, permission-scoped projection of finalized invoice lines for one lot."""

import re

from ..business_document_generation import invoices
from ..contact_store import ContactStore
from ..einvoice_snapshot import read_snapshot, snapshot_digest
from ..lot_economics import Booking, Component, Eur, historical_margin

FINAL_STATUSES = {"open", "partial", "paid", "overdue", "credited", "written_off"}
NET_AMOUNT = re.compile(r"[0-9]{1,12}\.[0-9]{2}")


def _line_set(lines, lot_id):
    return [line for line in lines if isinstance(line, dict) and line.get("object_id") == lot_id]


def _snapshot_lines(root, row, lot_id, candidate_lines):
    meta = row.get("einvoice_snapshot")
    if not isinstance(meta, dict) or not meta.get("sha256"):
        raise ValueError("No frozen evidence")
    snapshot = read_snapshot(root, row["invoice_id"])
    if (snapshot_digest(snapshot) != meta["sha256"]
            or snapshot.get("invoice_id") != row["invoice_id"]
            or snapshot.get("contact_id") != row["contact_id"]
            or snapshot.get("currency") != "EUR"):
        raise ValueError("Unexpected invoice snapshot")
    frozen = snapshot.get("lines")
    if not isinstance(frozen, list) or not all(isinstance(line, dict) for line in frozen):
        raise ValueError("Invalid invoice lines")
    lines = _line_set(frozen, lot_id)
    all_ids = [str(line.get("line_id", "")) for line in frozen]
    if (not lines or "" in all_ids or len(all_ids) != len(set(all_ids))
            or {str(line.get("line_id", "")) for line in lines}
            != {str(line.get("line_id", "")) for line in candidate_lines}):
        raise ValueError("Invoice positions are unclear")
    return snapshot, lines


def _buyer_name(snapshot):
    buyer = snapshot.get("buyer")
    label = buyer.get("name") if isinstance(buyer, dict) else None
    return " ".join(label.split()) if isinstance(label, str) else ""


def lot_invoice_evidence(root, lot_id, actor, labor_rows, *, invoice_rows=None):
    """Only sources under the existing contact-management permission count.

    A lot has no complete revenue, corrections or cost ledger in this report.
    The known subtotal must never be shown as its historical margin.
    """
    if not actor:
        raise ValueError("A signed-in source reader is required")
    bookings = []
    for row in labor_rows:
        if row["status"] in {"confirmed", "source-changed"}:
            bookings.append(row["booking"])
    contacts = ContactStore(root)
    evidence = []
    # Canonical invoice rows; snapshot entries returned by the directory
    # enumeration lack lifecycle status and are not invoices.
    rows = invoices(root) if invoice_rows is None else invoice_rows
    for row in rows:
        if row.get("status") not in FINAL_STATUSES or not row.get("document_id"):
            continue
        direct = _line_set(row.get("lines", []), lot_id)
        if not direct:
            continue
        try:
            contact = contacts.get(row["contact_id"], actor)
        except (KeyError, ValueError):
            continue
        if not contacts.can_manage_contact(contact, actor):
            continue
        if row.get("currency") != "EUR":
            evidence.append({"status": "unsupported-currency"})
            continue
        try:
            snapshot, lines = _snapshot_lines(root, row, lot_id, direct)
            amounts = []
            for line in lines:
                net = line.get("net_total")
                if not isinstance(net, str) or not NET_AMOUNT.fullmatch(net):
                    raise ValueError("Invalid line net amount")
                amounts.append(Eur(int(net.replace(".", ""))))
        except (ValueError, KeyError, TypeError):
            evidence.append({"status": "unverified-invoice"})
            continue
        for line, amount in zip(lines, amounts, strict=True):
            invoice_id = snapshot["invoice_id"]
            line_id = str(line["line_id"])
            bookings.append(Booking(booking_id=f"invoice:{invoice_id}:{line_id}",
                                    component=Component.REVENUE, amount=amount))
            evidence.append({
                "status": "verified", "number": snapshot["invoice_number"], "line": line_id,
                "invoice_id": invoice_id,
                "document_id": row["document_id"], "contact_id": snapshot["contact_id"],
                "buyer_name": _buyer_name(snapshot), "date": snapshot["issue_date"], "net": amount, "unassigned_adjustments": bool(
                    row.get("credit_notes") or row.get("write_offs")
                    or row.get("status") in {"credited", "written_off"}
                ),
            })
    totals = historical_margin(bookings, sources_complete=False)
    return evidence, totals

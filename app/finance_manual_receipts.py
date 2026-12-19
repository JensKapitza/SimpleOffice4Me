"""Private, explicit EÜR receipt selection for an existing bank transaction."""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import abort, current_app, flash, g, make_response, redirect, render_template, request, url_for

from .access_control import has_feature
from .auth import login_required
from .eur_store import EurReceiptStore
from .finance_booking_view import booking_return_params
from .finance_eur_receipts import SOURCE_TYPE, eligible_cents
from .finance_store import FinanceStore


_PAGE_SIZE = 25


def _context(transaction_id):
    if not has_feature(g.user, "documents"):
        abort(403)
    root = Path(current_app.config["DOCUMENT_ROOT"]).expanduser().resolve()
    store = FinanceStore(root)
    actor = str(g.user["username"])
    try:
        tx = store.bank_transaction(transaction_id, actor)
    except ValueError:
        abort(404)
    if tx["currency"] != "EUR":
        abort(404)
    params = booking_return_params(store, actor, tx, request.args)
    return store, actor, tx, {k: v for k, v in params.items() if k.startswith("booking_")}


def _available_receipts(store, actor, tx, remaining):
    if remaining <= 0:
        return []
    used = {}
    linked_here = set()
    for match in store.eur_receipt_matches(actor):
        key = match["source_id"]
        used[key] = used.get(key, 0) + match["allocated_cents"]
        if match["transaction_id"] == tx["transaction_id"]:
            linked_here.add(key)
    result = []
    for row in EurReceiptStore(store.root).list(actor):
        key = row["receipt_id"]
        gross_cents = eligible_cents(row, tx)
        available = min(remaining, gross_cents - used.get(key, 0))
        if row.get("document_id") and key not in linked_here and available > 0:
            result.append({
                "id": key, "party": row["party"], "date": row["receipt_date"],
                "number": row.get("receipt_number", ""),
                "gross": format(Decimal(gross_cents) / 100, ".2f"),
                "amount": format(Decimal(available) / 100, ".2f"),
            })
    return result


@login_required
def choose_receipt(transaction_id):
    store, actor, tx, args = _context(transaction_id)
    remaining = store.transaction_match_allocation(transaction_id, actor)["remaining_cents"]
    raw_page = request.args.get("receipt_page", "1")
    if len(raw_page) > 5 or not raw_page.isascii() or not raw_page.isdecimal() or int(raw_page) < 1:
        abort(400)
    page = int(raw_page)
    rows = _available_receipts(store, actor, tx, remaining)
    start = (page - 1) * _PAGE_SIZE
    if start and start >= len(rows):
        abort(404)
    response = make_response(render_template(
        "finance/manual_receipts.html", tx=tx, remaining=remaining, rows=rows[start:start + _PAGE_SIZE],
        match_context=args, page=page, has_next=start + _PAGE_SIZE < len(rows),
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


def _parse_amount(raw):
    try:
        amount = Decimal(raw.replace(",", "."))
        if not amount.is_finite() or not 0 < amount <= 999999999 or amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return int(amount * 100)
    except (InvalidOperation, ValueError):
        raise ValueError("Ungültiger Zuordnungsbetrag") from None


@login_required
def confirm_receipt(transaction_id):
    store, actor, tx, args = _context(transaction_id)
    try:
        source_id = request.form.get("receipt_id", "")
        raw_amount = request.form.get("allocated_amount", "")
        if len(source_id) > 100 or len(raw_amount) > 24:
            raise ValueError
        amount = _parse_amount(raw_amount)
        receipt = EurReceiptStore(store.root).get(source_id, actor)
        if not receipt.get("document_id") or eligible_cents(receipt, tx) <= 0:
            raise ValueError
        saved = store.confirm_transaction_match(transaction_id, SOURCE_TYPE, source_id, actor, score=0, allocated_cents=amount)
    except ValueError:
        flash("This receipt or amount can no longer be assigned." if g.language == "en"
              else "Dieser Beleg oder Betrag kann nicht mehr zugeordnet werden.")
        return redirect(url_for(".choose_receipt", transaction_id=transaction_id, **args))
    if saved["allocated_cents"] != amount:
        flash("This receipt already has a different assigned amount. The saved assignment was not changed." if g.language == "en"
              else "Für diesen Beleg ist bereits ein anderer Betrag zugeordnet. Die gespeicherte Zuordnung wurde nicht geändert.")
    else:
        flash("Receipt assigned." if g.language == "en" else "Beleg zugeordnet.")
    return redirect(url_for(".transaction_matches", transaction_id=transaction_id, **args))


def register_manual_receipts(blueprint):
    path = "/transactions/<transaction_id>/matches/choose-receipt"
    blueprint.add_url_rule(path, view_func=choose_receipt, methods=["GET"])
    blueprint.add_url_rule(path, view_func=confirm_receipt, methods=["POST"])

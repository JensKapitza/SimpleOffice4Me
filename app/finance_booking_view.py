"""Date-range and pagination view for finance bank bookings."""
import json
from datetime import date, timedelta

from flask import request

from .finance_store import BANK_BOOKING_PAGE_SIZE


def booking_period_choices(today: date) -> dict[str, tuple[str, str]]:
    """Calendar ranges for booking dates, using the existing period rules."""
    from .eur_period_exports import ReceiptPeriod

    previous = today.replace(day=1) - timedelta(days=1)
    quarter = (today.month - 1) // 3 + 1
    return {
        "month": ReceiptPeriod(today.year, today.month, None, "booking").date_range(),
        "previous": ReceiptPeriod(previous.year, previous.month, None, "booking").date_range(),
        "quarter": ReceiptPeriod(today.year, None, quarter, "booking").date_range(),
    }


def _bank_booking_view(store, actor, selected, args=None):
    display = args is None
    if display:
        args = request.args
    start, end = (args.get(field, "").strip() for field in ("booking_from", "booking_to"))
    raw_page = args.get("booking_page", "1")
    view = {"start": start[:10], "end": end[:10], "page": 1, "more": False, "invalid": False}
    if not selected:
        return [], view
    try:
        if any(value and (len(value) != 10 or date.fromisoformat(value).isoformat() != value) for value in (start, end)):
            raise ValueError
        if start and end and start > end:
            raise ValueError
        if not raw_page.isascii() or not raw_page.isdecimal() or not 1 <= len(raw_page) <= 5:
            raise ValueError
        page = int(raw_page)
        if page < 1:
            raise ValueError
    except ValueError:
        view["invalid"] = True
        return [], view
    batch_id = args.get("booking_import", "")
    if batch_id:
        batches = store.statement_imports(selected, actor, batch_id=batch_id) if len(batch_id) <= 100 else []
        if not batches:
            view.update(invalid=True, import_unavailable=True)
            return [], view
        view["batch"] = batches[0]
    size = BANK_BOOKING_PAGE_SIZE
    rows = store.bank_transactions(selected, actor, limit=size + 1, offset=(page - 1) * size,
                                   booking_from=start, booking_to=end, import_batch_id=batch_id)
    view.update(page=page, more=len(rows) > size)
    rows = rows[:size]
    if display:
        allocations = store.booking_match_amounts(selected, actor, {row["transaction_id"] for row in rows})
        for row in rows:
            allocated = allocations.get(row["transaction_id"])
            if allocated is None:
                continue
            total = abs(int(row["amount_cents"]))
            row["allocation"] = {
                "allocated": allocated, "remaining": max(0, total - allocated),
                "state": ("review" if allocated < 0 or allocated > total else
                          "zero" if not total else "open" if not allocated else
                          "full" if allocated == total else "partial"),
            }
    return rows, view

_FILE_ORIGINS = {"file", "csv", "camt", "mt940"}


def _has_fints_origin(raw: str) -> bool:
    # Only FinTS's own normalizer persists this explicit marker on non-file rows.
    if not raw or len(raw) > 4096:
        return False
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    return (isinstance(data, dict) and data.get("source") == "fints"
            and all(isinstance(data.get(key), str) for key in ("status", "customer_reference", "bank_reference")))


def booking_origins(store, actor, account, rows):
    """Project known saved origins without guessing from filenames, IDs or amounts."""
    batches = {row["import_batch_id"] for row in rows if row["import_batch_id"]}
    imports = store.booking_import_origins(account, actor, batches) if batches else {}
    result = {}
    for row in rows:
        batch_id = row["import_batch_id"]
        saved = imports.get(batch_id)
        if saved and saved["source_type"] in _FILE_ORIGINS:
            name = saved["source_name"].replace("\\", "/").rsplit("/", 1)[-1]
            result[row["transaction_id"]] = (saved["source_type"], name if name not in {".", ".."} else "")
        elif not batch_id and _has_fints_origin(row.get("raw_json", "")):
            result[row["transaction_id"]] = ("fints", "")
    return result


_RETURN_FIELDS = ("booking_from", "booking_to", "booking_page", "booking_import")


def booking_return_params(store, actor, transaction, supplied):
    """Reuse the actual owner-scoped list and retain only the selected booking's page."""
    account = transaction["account_id"]  # Only from an already authorized store read.
    base = {"account_id": account}
    if not any(key in supplied for key in _RETURN_FIELDS):
        return base
    if any(len(supplied.getlist(key)) > 1 for key in _RETURN_FIELDS):
        return base
    args = {key: supplied[key] for key in _RETURN_FIELDS if key in supplied}
    rows, view = _bank_booking_view(store, actor, account, args)
    transaction_id = transaction["transaction_id"]
    if view["invalid"]:
        return base
    selected_page = any(row["transaction_id"] == transaction_id for row in rows)
    # A new booking can move a still-matching row to another page during receipt entry.
    if not selected_page:
        date_value = transaction.get("booking_date", "")
        if ((view["start"] and date_value < view["start"])
                or (view["end"] and date_value > view["end"])
                or (view.get("batch") and transaction.get("import_batch_id") != view["batch"]["batch_id"])
                or not (view["start"] or view["end"] or view.get("batch"))):
            return base
    return {
        **base, "booking_page": view["page"] if selected_page else 1,
        **({"booking_from": view["start"]} if view["start"] else {}),
        **({"booking_to": view["end"]} if view["end"] else {}),
        **({"booking_import": view["batch"]["batch_id"]} if view.get("batch") else {}),
        **({"_anchor": "bank-booking-" + transaction_id} if selected_page else {}),
    }


"""Date-range and pagination view for finance bank bookings."""
from datetime import date

from flask import request


def _bank_booking_view(store, actor, selected):
    start, end = (request.args.get(field, "").strip() for field in ("booking_from", "booking_to"))
    raw_page = request.args.get("booking_page", "1")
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
    batch_id = request.args.get("booking_import", "")
    if batch_id:
        batches = store.statement_imports(selected, actor, batch_id=batch_id) if len(batch_id) <= 100 else []
        if not batches:
            view.update(invalid=True, import_unavailable=True)
            return [], view
        view["batch"] = batches[0]
    size = 100
    rows = store.bank_transactions(selected, actor, limit=size + 1, offset=(page - 1) * size,
                                   booking_from=start, booking_to=end, import_batch_id=batch_id)
    view.update(page=page, more=len(rows) > size)
    return rows[:size], view

"""Private, read-only comparison of evidenced recycler visits across lots."""
from collections import defaultdict

from flask import abort, make_response, render_template, request

from ..auth import login_required
from ..contact_store import ContactStore
from ..lot_economics import Eur, invoice_date_range
from .lot_invoice_evidence_routes import _financial_values, _handoff_rows
from .lot_labor_routes import _actor, _uuid
from .lot_movements import LotMovementLog
from .routes import _root, _store, bp


MAX_VISITS = 100
MAX_NAME_QUERY = 96


def _contact_label(contacts, identity, actor):
    try:
        row = contacts.get(identity, actor)
        if contacts.can_manage_contact(row, actor):
            return row.get("fields", {}).get("display_name") or "Kontakt ohne Bezeichnung"
    except (OSError, ValueError):
        return None
    return None


def _selected_visits(actor, start, end, selected, name_query):
    contacts = ContactStore(_root())
    by_lot, labels = defaultdict(list), {}
    selected = _uuid(selected) if selected else ""
    if selected and _contact_label(contacts, selected, actor) is None:
        raise ValueError("Nicht verfügbar")
    name_needle = name_query.casefold()
    count = 0
    for departure in LotMovementLog(_store()).recycler_visits_between(start, end):
        identity = departure["contact_id"]
        if selected and selected != identity:
            continue
        if identity not in labels:
            labels[identity] = _contact_label(contacts, identity, actor)
        label = labels[identity]
        if label is None or (name_needle and name_needle not in label.casefold()):
            continue
        count += 1
        if count > MAX_VISITS:
            raise OverflowError("Zeitraum oder Verwerter eingrenzen")
        by_lot[departure["lot_id"]].append(departure)
    return by_lot, labels


def _build_comparison(actor, by_lot, labels):
    groups = {}
    for lot_id, departures in by_lot.items():
        try:
            values = _financial_values(lot_id, actor, invoice_rows=[])
        except ValueError:
            continue
        by_visit = {row["id"]: row for row in _handoff_rows(
            lot_id, actor, values["costs"], values["proceeds"], values["labor"], departures=departures,
        )[0]}
        for departure in departures:
            identity = departure["contact_id"]
            group = groups.setdefault(identity, {"id": identity, "name": labels[identity], "visits": []})
            group["visits"].append({**by_visit[departure["event_id"]],
                                    "lot_id": lot_id, "lot_name": values["lot"]["name"]})
    for group in groups.values():
        group["visits"].sort(key=lambda row: (row["at"], row["id"]), reverse=True)
        subtotals = [row["subtotal"].cents for row in group["visits"] if row.get("subtotal") is not None]
        group["complete"] = len(subtotals)
        group["subtotal"] = Eur(sum(subtotals)) if subtotals else None
    return sorted(groups.values(), key=lambda row: (row["name"].casefold(), row["id"]))


@bp.get("/lots/evidence/recyclers")
@login_required
def lot_recycler_comparison():
    actor = _actor()
    inputs = [request.args.getlist(key) for key in ("first", "last", "recipient", "q")]
    if any(len(values) > 1 for values in inputs):
        abort(400)
    first, last, recipient, name_query = (values[0] if values else "" for values in inputs)
    name_query = name_query.strip()
    if len(name_query) > MAX_NAME_QUERY:
        abort(400)
    groups, state, error = [], 200, ""
    searched = bool(first or last or recipient or name_query)
    if searched:
        try:
            start, end = invoice_date_range(first, last)
            if start is None or end is None or (end - start).days > 365:
                raise ValueError("Zeitraum")
            by_lot, labels = _selected_visits(actor, start.isoformat(), end.isoformat(), recipient, name_query)
            groups = _build_comparison(actor, by_lot, labels)
        except OverflowError:
            error, state = "Mehr als 100 sichtbare Übergaben. Bitte Zeitraum kürzen oder nach einem Verwerternamen filtern.", 400
        except ValueError:
            error, state = "Bitte einen Zeitraum mit höchstens 366 Tagen und einen zugänglichen Verwerter wählen.", 400
    response = make_response(render_template(
        "library/lot_recycler_comparison.html", groups=groups, first=first[:10], last=last[:10],
        recipient=recipient[:36] if not error else "", q=name_query, searched=searched, error=error,
    ), state)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

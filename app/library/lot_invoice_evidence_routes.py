"""Private lot evidence drawn from existing business records."""

from pathlib import Path
from uuid import uuid4
from itertools import islice

from flask import abort, current_app, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from ..business_document_generation import invoices
from ..document_store import DocumentStore
from ..lot_economics import (
    Eur, combine_recipient_aliases, evidence_state, filter_invoice_recipients, invoice_comparison_by_recipient,
    invoice_date_in_range, invoice_date_range, recycler_evidence_subtotal,
)
from .lot_cost_evidence import LotCostEvidence, RECYCLER_PROCEEDS
from .lot_economics_routes import _amount
from .lot_invoice_evidence import lot_invoice_evidence
from .lot_labor_routes import _actor, _handoff_display, _lot, _recycler_label, _service
from .lot_movements import LotMovementLog, ReceiptFamilyLimit
from .routes import _objects, _root, _store, bp


COST_LABELS = {"procurement": "Einkauf", "processing": "Externe Verwertung oder Bearbeitung"}
EVIDENCE_LABELS = {**COST_LABELS, RECYCLER_PROCEEDS: "Erlös laut Verwerterabrechnung"}


def _costs():
    return LotCostEvidence(_store(), _objects(), DocumentStore(_root()))


def _cost_signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="simpleoffice.lot-cost.v1")


def _document_label(source):
    return Path(source.get("last_path") or "").name or source["document_id"]


@bp.get("/lots/evidence/<uuid:lot_id>")
@login_required
def lot_financial_evidence(lot_id):
    return _report(str(lot_id), _actor())


def _financial_values(lot_id, actor, invoice_rows=None):
    """Reuse the single-lot permissions and arithmetic in read-only views."""
    lot = _lot(lot_id)
    labor = _service().for_lot(lot_id, actor=actor)
    evidence, known = lot_invoice_evidence(_root(), lot_id, actor, labor, invoice_rows=invoice_rows)
    service = _costs()
    invoice_positions = {}
    for line in evidence:
        if line["status"] == "verified":
            invoice_positions.setdefault(line["document_id"], []).append(line)
    cost_rows, proceeds_rows = [], []
    for row in service.for_lot(lot_id):
        if row["status"] != "confirmed":
            rows = proceeds_rows if row["proceeds"] else cost_rows
            rows.append({"status": "unavailable", "handoff_id": row["handoff_id"], "bucket": row["bucket"]})
            continue
        record, effective = row["record"], row["effective"]
        history = [{**entry, "category": EVIDENCE_LABELS[entry["category"]], "amount": Eur(entry["net_cents"])}
                   for entry in [record, *record.get("corrections", [])]]
        rows = proceeds_rows if effective["category"] == RECYCLER_PROCEEDS else cost_rows
        rows.append({"status": "confirmed", "amount": row["booking"].value(), "at": effective["at"],
                          "actor": effective["actor"], "category": EVIDENCE_LABELS[effective["category"]],
                          "bucket": effective["category"], "handoff_id": record.get("handoff_id", ""),
                          "history": history, "document": _document_label(row["source"]),
                          "document_id": record["document_id"],
                          "invoice_positions": invoice_positions.get(record["document_id"], ())
                          if effective["category"] == RECYCLER_PROCEEDS else ()})
    confirmed_costs = [row for row in cost_rows if row["status"] == "confirmed"]
    by_kind = {}
    for kind in COST_LABELS:
        entries = [row["amount"].cents for row in confirmed_costs if row["bucket"] == kind]
        by_kind[kind] = Eur(sum(entries)) if entries else None
    known_costs = Eur(sum(row["amount"].cents for row in confirmed_costs)) if confirmed_costs else None
    confirmed_proceeds = [row for row in proceeds_rows if row["status"] == "confirmed"]
    proceeds_total = Eur(sum(row["amount"].cents for row in confirmed_proceeds)) if confirmed_proceeds else None
    has_labor = any("booking" in x for x in labor)
    has_invoices = any(x["status"] == "verified" for x in evidence)
    covered_balance = known.known_subtotal - known_costs if has_labor and has_invoices and known_costs is not None else None
    labor_open = any(row["status"] != "confirmed" for row in labor)
    cost_open = any(row["status"] != "confirmed" for row in cost_rows)
    proceeds_open = any(row["status"] != "confirmed" for row in proceeds_rows)
    evidence_inputs = (
        ("Erlösnachweis", proceeds_total, proceeds_open),
        ("Kostennachweis", known_costs, cost_open),
        ("Zeitnachweis", known.labor if has_labor else None, labor_open),
    )
    states = [(label, evidence_state(amount, needs_review=changed)) for label, amount, changed in evidence_inputs]
    recycler_gaps = [
        f"{label} fehlt" if state == "missing" else f"{label} prüfen"
        for label, state in states if state != "confirmed"
    ]
    recycler_balance = recycler_evidence_subtotal(
        proceeds_total, known_costs, known.labor,
    ) if not recycler_gaps else None
    return dict(
        lot=lot, evidence=evidence, known=known, labor_open=labor_open, labor=labor,
        has_labor=has_labor, has_invoices=has_invoices, costs=cost_rows, proceeds=proceeds_rows,
        proceeds_total=proceeds_total, known_costs=known_costs, by_kind=by_kind,
        covered_balance=covered_balance, cost_open=cost_open, recycler_balance=recycler_balance, recycler_gaps=recycler_gaps,
    )


@bp.get("/lots/evidence/<uuid:lot_id>/receipt")
@login_required
def lot_receipt_financial_evidence(lot_id):
    actor = _actor()
    try:
        family = LotMovementLog(_store()).receipt_family(str(lot_id), limit=64)
        source_rows = invoices(_root())
        reports = [_financial_values(member, actor, invoice_rows=source_rows) for member in family]
        totals, gaps = _receipt_totals(reports)
    except ReceiptFamilyLimit:
        return _receipt_response(origin=_lot(str(lot_id)), too_large=True, status=422)
    except ValueError:
        abort(404)
    # The verified rows already use the same contact-management gate as invoice detail.
    invoiced_positions = [
        {"lot": report["lot"], "line": line}
        for report in reports for line in report["evidence"] if line["status"] == "verified"
    ]
    return _receipt_response(
        origin=reports[0]["lot"], members=[report["lot"] for report in reports], totals=totals, gaps=gaps,
        invoiced_positions=invoiced_positions,
    )


def _receipt_response(*, status=200, **values):
    response = make_response(render_template("library/lot_receipt_financial_evidence.html", **values), status)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _receipt_totals(reports):
    totals = dict.fromkeys(("sales", "recovery", "procurement", "processing", "labor"))
    gaps = set()
    invoice_docs, seen = set(), set()

    def include(bucket, identity, amount):
        if identity in seen:
            raise ValueError("Duplicate financial evidence in receipt")
        seen.add(identity)
        totals[bucket] = (totals[bucket] or Eur(0)) + amount

    for report in reports:
        for line in report["evidence"]:
            if line["status"] != "verified":
                gaps.add("invoice")
                continue
            if line["unassigned_adjustments"]:
                gaps.add("adjustments")
            invoice_docs.add(line["document_id"])
            include("sales", ("invoice", line["invoice_id"], line["line"]), line["net"])

    for report in reports:
        for bucket, rows in (("cost", report["costs"]), ("recovery", report["proceeds"])):
            for row in rows:
                if row["status"] != "confirmed":
                    gaps.add("document")
                elif row["document_id"] in invoice_docs:
                    # Do not assume a whole document and a line are independent amounts.
                    gaps.add("overlap")
                else:
                    include(row["bucket"] if bucket == "cost" else bucket,
                            ("document", row["document_id"]), row["amount"])
        for row in report["labor"]:
            if row["status"] != "confirmed":
                gaps.add("time")
                continue
            booking = row["booking"]
            if booking.value() is None:
                gaps.add("time")
            else:
                include("labor", ("time", booking.booking_id), booking.value())
    return totals, gaps


def _handoff_rows(lot_id, actor, costs, proceeds, labor, *, departures=None):
    if departures is None:
        departures = LotMovementLog(_store()).recycling_handoffs(lot_id)
    if not departures:
        return [], 0
    by_departure = {}
    unmatched = 0
    for category, rows in (("cost", costs), ("proceeds", proceeds), ("labor", labor)):
        for row in rows:
            ref = row.get("handoff_id")
            if ref:
                by_departure.setdefault(ref, {}).setdefault(category, []).append(row)
            elif category == "proceeds" or row.get("bucket") == "processing":
                unmatched += 1
    result = []
    for departure in reversed(departures):
        ref = departure["event_id"]
        cells = {}
        for category in ("cost", "proceeds", "labor"):
            booked = by_departure.get(ref, {}).get(category, [])
            amounts = [
                (row["booking"].value() if category == "labor" else row["amount"]).cents
                for row in booked if row["status"] == "confirmed"
            ]
            cells[category] = Eur(sum(amounts)) if amounts and len(amounts) == len(booked) else None
        if all(cells[kind] is not None for kind in ("cost", "proceeds", "labor")):
            cells["subtotal"] = recycler_evidence_subtotal(cells["proceeds"], cells["cost"], cells["labor"])
        result.append({**_handoff_display(departure, actor), **cells})
    return result, unmatched


def _report(lot_id, actor, *, status=200, error="", review=None, confirmation=""):
    try:
        values = _financial_values(str(lot_id), actor)
    except ValueError:
        abort(404)
    lot, service, documents = values["lot"], _costs(), []
    if not review:
        for document_id in islice(lot.get("document_ids", ()), 80):
            try:
                source = service.source(lot_id, document_id)
            except ValueError:
                continue
            documents.append((document_id, _document_label(source)))
    handoffs, unallocated = _handoff_rows(lot_id, actor, values["costs"], values["proceeds"], values["labor"])
    response = make_response(render_template(
        "library/lot_invoice_evidence.html", handoffs=handoffs, unallocated=unallocated, **values, documents=documents, evidence_labels=EVIDENCE_LABELS,
        review=review, confirmation=confirmation, error=error,
    ), status)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.route("/lots/evidence/compare", methods=["GET", "POST"])
@login_required
def lot_financial_compare():
    actor = _actor()
    posted = request.method == "POST"
    actions = request.form.getlist("action") if posted else []
    action = actions[0] if len(actions) == 1 else "compare"
    query = (request.form if posted else request.args).get("q", "")[:96].strip()
    recipient_filter = request.form.get("recipient", "")[:96].strip() if posted else ""
    group_contacts = posted and request.form.getlist("group_contacts") == ["yes"]
    selected, selected_rows, reports = [], {}, []
    error = ""
    date_values = [request.form.getlist(key) if posted else [] for key in ("invoice_from", "invoice_until")]
    date_bounds = (None, None)
    date_start, date_end = [values[0] if values else "" for values in date_values]
    try:
        if any(len(values) > 1 for values in date_values):
            raise ValueError("Repeated date")
        date_bounds = invoice_date_range(date_start, date_end)
    except ValueError:
        error = "Wähle einen gültigen Rechnungszeitraum. Das Enddatum darf nicht vor dem Startdatum liegen."
    submitted = request.form.getlist("lot") if posted else request.args.getlist("first")
    if len(actions) > 1 or action not in {"compare", "search"}:
        error = "Unbekannte Aktion für den Belegvergleich."
    elif len(submitted) > (2 if posted else 1):
        error = "Wähle zwei verschiedene Inventarobjekte."
    else:
        try:
            for raw in submitted:
                if raw:
                    row = _lot(raw)
                    selected_rows[row["object_id"]] = row
                    selected.append(row["object_id"])
                else:
                    selected.append("")
        except ValueError:
            selected, selected_rows = [], {}
            error = "Mindestens ein Inventarobjekt ist nicht verfügbar."
    if posted and action == "compare" and not error:
        if len(selected) != 2 or not all(selected) or len(set(selected)) != 2:
            error = "Wähle zwei verschiedene Inventarobjekte."
        else:
            invoice_rows = invoices(_root())
            try:
                reports = [_financial_values(lot_id, actor, invoice_rows) for lot_id in selected]
            except ValueError:
                error = "Mindestens ein Inventarobjekt ist nicht verfügbar."
    needle = query.casefold()
    search = islice((
        item for item in _objects().iter_objects() if not needle or needle in item["name"].casefold()
        or needle in item["object_id"] or needle in item.get("display_id", "").casefold()
    ), 61)
    matches = list(search)
    choices = {**selected_rows, **{item["object_id"]: item for item in matches[:60]}}
    recipient_rows = invoice_comparison_by_recipient([
        [(line["contact_id"], line["buyer_name"], line["net"]) for line in report["evidence"]
         if line["status"] == "verified" and invoice_date_in_range(line["date"], date_bounds)]
        for report in reports
    ])
    if group_contacts:
        recipient_rows = combine_recipient_aliases(recipient_rows)
    filtered_recipients, recipients_limited = filter_invoice_recipients(recipient_rows, recipient_filter)
    response = make_response(render_template(
        "library/lot_financial_compare.html", choices=choices.values(), reports=reports,
        query=query, selected=selected, error=error, limited=len(matches) > 60,
        recipient_rows=filtered_recipients, recipients_limited=recipients_limited,
        recipient_filter=recipient_filter, group_contacts=group_contacts,
        invoice_from=date_start[:10], invoice_until=date_end[:10], date_filtered=any(date_bounds),
    ), 400 if error else 200)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.post("/lots/evidence/<uuid:lot_id>/cost/review")
@login_required
def lot_cost_review(lot_id):
    actor = _actor()
    lot_id = str(lot_id)
    try:
        if any(len(request.form.getlist(field)) != 1 for field in ("document", "category", "amount", "whole")):
            raise ValueError("Incomplete cost evidence")
        document = request.form["document"]
        category = request.form["category"]
        if request.form["whole"] != "yes" or category not in EVIDENCE_LABELS:
            raise ValueError("Costs must belong to exactly this lot")
        amount = _amount(request.form["amount"].strip())
        service = _costs()
        source = service.source(lot_id, document)
        operation = request.form.getlist("operation")
        if operation not in ([], ["correction"]):
            raise ValueError("Unknown cost action")
        departures = request.form.getlist("handoff")
        if len(departures) > 1 or (operation and departures and departures[0]):
            raise ValueError("A correction keeps the existing handoff")
        departure = service.handoff(lot_id, departures[0] if departures else "", category)
        revision_info = service.correction_preview(lot_id, document, source["sha256"]) if operation else None
        if revision_info and not service.same_direction(revision_info[1], category):
            return _report(lot_id, actor, status=400,
                           error="Eine Korrektur darf einen Kostenbeleg nicht in einen Erlösbeleg umwandeln oder umgekehrt.")
        if revision_info and revision_info[1:] == (category, amount.cents):
            raise ValueError("No correction")
    except ValueError:
        return _report(lot_id, actor, status=400,
                       error="Bitte wähle einen verknüpften Beleg und gib einen Nettobetrag für genau dieses Los ein.")
    payload = {"actor": actor, "lot": lot_id, "document": document, "category": category,
               "cents": amount.cents, "digest": source["sha256"]}
    review = {"document": _document_label(source), "category": EVIDENCE_LABELS[category], "amount": amount}
    if departure:
        payload["handoff"] = departure["event_id"]
        review["handoff"] = {"recipient": _recycler_label(departure["contact_id"], actor),
                             "at": departure["at"]}
    if revision_info:
        revision, old_category, old_cents = revision_info
        payload.update(revision=revision, revision_id=str(uuid4()))
        review.update(previous_category=EVIDENCE_LABELS[old_category], previous_amount=Eur(old_cents))
    return _report(lot_id, actor, review=review, confirmation=_cost_signer().dumps(payload))


@bp.post("/lots/evidence/<uuid:lot_id>/cost/confirm")
@login_required
def lot_cost_confirm(lot_id):
    actor = _actor()
    lot_id = str(lot_id)
    raw = request.form.get("confirmation", "")
    if len(raw) > 4000:
        abort(400)
    try:
        payload = _cost_signer().loads(raw, max_age=300)
    except BadData:
        return _report(lot_id, actor, status=400, error="Die Vorschau ist ungültig oder abgelaufen.")
    if payload["actor"] != actor or payload["lot"] != lot_id:
        abort(403)
    try:
        service = _costs()
        fields = {"category": payload["category"], "cents": payload["cents"], "actor": actor, "digest": payload["digest"]}
        if "revision" in payload:
            service.confirm_correction(lot_id, payload["document"], **fields,
                                       revision=payload["revision"], revision_id=payload["revision_id"])
        else:
            service.confirm(lot_id, payload["document"], **fields, handoff_id=payload.get("handoff", ""))
    except ValueError:
        return _report(lot_id, actor, status=409,
                       error="Beleg oder Zuordnung haben sich geändert oder sind nicht mehr verfügbar. Bitte prüfe den aktuellen Stand.")
    return redirect(url_for("library.lot_financial_evidence", lot_id=lot_id, _anchor="lot-costs"), code=303)

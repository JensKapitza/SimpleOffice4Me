"""Private lot evidence drawn from existing business records."""

from pathlib import Path
from uuid import uuid4
from itertools import islice

from flask import abort, current_app, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from ..document_store import DocumentStore
from ..lot_economics import Eur
from .lot_cost_evidence import LotCostEvidence, RECYCLER_PROCEEDS
from .lot_economics_routes import _amount
from .lot_invoice_evidence import lot_invoice_evidence
from .lot_labor_routes import _actor, _lot, _service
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


def _report(lot_id, actor, *, status=200, error="", review=None, confirmation=""):
    try:
        lot = _lot(str(lot_id))
        labor = _service().for_lot(str(lot_id), actor=actor)
        evidence, known = lot_invoice_evidence(_root(), str(lot_id), actor, labor)
    except ValueError:
        abort(404)
    service = _costs()
    invoice_positions = {}
    for line in evidence:
        if line["status"] == "verified":
            invoice_positions.setdefault(line["document_id"], []).append(line)
    cost_rows, proceeds_rows, documents = [], [], []
    for row in service.for_lot(lot_id):
        if row["status"] != "confirmed":
            rows = proceeds_rows if row["proceeds"] else cost_rows
            rows.append({"status": "unavailable"})
            continue
        record, effective = row["record"], row["effective"]
        history = [{**entry, "category": EVIDENCE_LABELS[entry["category"]], "amount": Eur(entry["net_cents"])}
                   for entry in [record, *record.get("corrections", [])]]
        rows = proceeds_rows if effective["category"] == RECYCLER_PROCEEDS else cost_rows
        rows.append({"status": "confirmed", "amount": row["booking"].value(), "at": effective["at"],
                          "actor": effective["actor"], "category": EVIDENCE_LABELS[effective["category"]],
                          "bucket": effective["category"],
                          "history": history, "document": _document_label(row["source"]),
                          "invoice_positions": invoice_positions.get(record["document_id"], ())
                          if effective["category"] == RECYCLER_PROCEEDS else ()})
    if not review:
        for document_id in islice(lot.get("document_ids", ()), 80):
            try:
                source = service.source(lot_id, document_id)
            except ValueError:
                continue
            documents.append((document_id, _document_label(source)))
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
    response = make_response(render_template(
        "library/lot_invoice_evidence.html", lot=lot, evidence=evidence, known=known,
        labor_open=any(x["status"] != "confirmed" for x in labor),
        has_labor=has_labor, has_invoices=has_invoices,
        costs=cost_rows, proceeds=proceeds_rows, proceeds_total=proceeds_total,
        documents=documents, evidence_labels=EVIDENCE_LABELS,
        known_costs=known_costs, by_kind=by_kind, covered_balance=covered_balance,
        cost_open=any(row["status"] != "confirmed" for row in cost_rows),
        review=review, confirmation=confirmation, error=error,
    ), status)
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
            service.confirm(lot_id, payload["document"], **fields)
    except ValueError:
        return _report(lot_id, actor, status=409,
                       error="Beleg oder Zuordnung haben sich geändert oder sind nicht mehr verfügbar. Bitte prüfe den aktuellen Stand.")
    return redirect(url_for("library.lot_financial_evidence", lot_id=lot_id, _anchor="lot-costs"), code=303)

"""Private lot-cost evidence drawn from existing business records."""

from pathlib import Path
from itertools import islice

from flask import abort, current_app, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from ..document_store import DocumentStore
from ..lot_economics import Eur
from .lot_cost_evidence import LotCostEvidence
from .lot_economics_routes import _amount
from .lot_invoice_evidence import lot_invoice_evidence
from .lot_labor_routes import _actor, _lot, _service
from .routes import _objects, _root, _store, bp


COST_LABELS = {"procurement": "Einkauf", "processing": "Externe Verwertung oder Bearbeitung"}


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
    cost_rows, documents = [], []
    for row in service.for_lot(lot_id):
        if row["status"] != "confirmed":
            cost_rows.append({"status": "unavailable"})
            continue
        record = row["record"]
        cost_rows.append({"status": "confirmed", "amount": row["booking"].value(), "at": record["at"],
                          "actor": record["actor"], "category": COST_LABELS[record["category"]],
                          "document": _document_label(row["source"])})
    if not review:
        for document_id in islice(lot.get("document_ids", ()), 80):
            try:
                source = service.source(lot_id, document_id)
            except ValueError:
                continue
            documents.append((document_id, _document_label(source)))
    cost_values = [row["amount"].cents for row in cost_rows if row["status"] == "confirmed"]
    response = make_response(render_template(
        "library/lot_invoice_evidence.html", lot=lot, evidence=evidence, known=known,
        labor_open=any(x["status"] != "confirmed" for x in labor),
        has_labor=any("booking" in x for x in labor), has_invoices=any(x["status"] == "verified" for x in evidence),
        costs=cost_rows, documents=documents, cost_labels=COST_LABELS,
        known_costs=Eur(sum(cost_values)) if cost_values else None,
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
        if request.form["whole"] != "yes" or category not in COST_LABELS:
            raise ValueError("Costs must belong to exactly this lot")
        amount = _amount(request.form["amount"].strip())
        source = _costs().source(lot_id, document)
    except ValueError:
        return _report(lot_id, actor, status=400,
                       error="Bitte wähle einen verknüpften Beleg und gib einen Nettobetrag für genau dieses Los ein.")
    payload = {"actor": actor, "lot": lot_id, "document": document, "category": category,
               "cents": amount.cents, "digest": source["sha256"]}
    review = {"document": _document_label(source), "category": COST_LABELS[category], "amount": amount}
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
        _costs().confirm(lot_id, payload["document"], category=payload["category"], cents=payload["cents"],
                         actor=actor, digest=payload["digest"])
    except ValueError:
        return _report(lot_id, actor, status=409,
                       error="Der Beleg ist geändert, nicht mehr verfügbar oder bereits zugeordnet.")
    return redirect(url_for("library.lot_financial_evidence", lot_id=lot_id, _anchor="lot-costs"), code=303)

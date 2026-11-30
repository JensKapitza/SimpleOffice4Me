"""Private lot-cost evidence drawn from existing business records."""

from flask import abort, make_response, render_template

from ..auth import login_required
from .lot_invoice_evidence import lot_invoice_evidence
from .lot_labor_routes import _actor, _lot, _service
from .routes import _root, bp


@bp.get("/lots/evidence/<uuid:lot_id>")
@login_required
def lot_financial_evidence(lot_id):
    actor = _actor()
    try:
        lot = _lot(str(lot_id))
        labor = _service().for_lot(str(lot_id), actor=actor)
        evidence, known = lot_invoice_evidence(_root(), str(lot_id), actor, labor)
    except ValueError:
        abort(404)
    response = make_response(render_template("library/lot_invoice_evidence.html", lot=lot, evidence=evidence,
                                             known=known, labor_open=any(x["status"] != "confirmed" for x in labor),
                                             has_labor=any("booking" in x for x in labor),
                                             has_invoices=any(x["status"] == "verified" for x in evidence)))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

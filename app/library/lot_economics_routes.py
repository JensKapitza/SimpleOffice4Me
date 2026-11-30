"""Internal, disposable estimates; never turn form input into bookings."""

import re

from flask import abort, g, make_response, render_template, request

from ..auth import login_required
from ..lot_economics import BookedWork, Eur, Scenario, compare_scenarios
from .routes import bp

AMOUNT = re.compile(r"[0-9]{1,10}(?:[.,][0-9]{1,2})?")
MINUTES = re.compile(r"[0-9]{1,6}")
FIELDS = (
    ("revenue", "Künftige Nettoerlöse (€)", "Future net sales (€)"),
    ("credits", "Erwartete Erstattungen an Kunden (€)", "Expected refunds to customers (€)"),
    ("cost", "Weitere vermeidbare Kosten (€)", "Other avoidable costs (€)"),
    ("minutes", "Interner Aufwand (Minuten)", "Internal work (minutes)"),
    ("rate", "Interner Kostensatz (€/Stunde)", "Internal hourly cost (€)"),
)
ROUTES = (("current", "Bisheriger Weg", "Current route"), ("alternative", "Plan B", "Plan B"))


def _amount(raw):
    if not AMOUNT.fullmatch(raw):
        raise ValueError("amount")
    whole, _, fraction = raw.replace(",", ".").partition(".")
    return Eur(int(whole) * 100 + int(fraction.ljust(2, "0")))


def _parse(minute_field, raw):
    if not raw:
        return None
    if not minute_field:
        return _amount(raw)
    if not MINUTES.fullmatch(raw):
        raise ValueError("minutes")
    return int(raw)


@bp.route("/lots/estimate", methods=["GET", "POST"])
@login_required
def lot_economics_estimate():
    if not g.user or not g.user["is_admin"]:
        abort(403)
    values, errors, incomplete = {}, set(), {}
    result = None
    english = g.language == "en"
    if request.method == "POST":
        parsed = {}
        keys = [f"{key}_{field}" for key, _, _ in ROUTES for field, _, _ in FIELDS] + ["sunk"]
        for name in keys:
            raw = request.form.get(name, "").strip()
            # Show only a bounded value; duplicate numbers are ambiguous.
            values[name] = raw[:16]
            try:
                if len(request.form.getlist(name)) > 1:
                    raise ValueError("duplicate")
                parsed[name] = _parse(name.endswith("_minutes"), raw)
            except ValueError:
                errors.add(name)
        if not errors:
            scenarios = []
            for key, de, en in ROUTES:
                data = {field: parsed[f"{key}_{field}"] for field, _, _ in FIELDS}
                rate = Eur(0) if data["minutes"] == 0 and data["rate"] is None else data["rate"]
                incomplete[key] = [
                    (en_label if english else de_label) for field, de_label, en_label in FIELDS
                    if data[field] is None and not (field == "rate" and data["minutes"] == 0)
                ]
                scenarios.append(Scenario(label=en if english else de, future_revenue=data["revenue"],
                                          future_credits=data["credits"], avoidable_costs=data["cost"],
                                          future_work=BookedWork(data["minutes"], rate)))
            result = compare_scenarios(*scenarios, shared_sunk_cost=parsed["sunk"])
    response = make_response(render_template(
        "library/lot_economics.html", fields=FIELDS, routes=ROUTES, values=values, errors=errors,
        result=result, incomplete=incomplete, english=english,
    ), 400 if errors else 200)
    response.headers["Cache-Control"] = "private, no-store"
    return response

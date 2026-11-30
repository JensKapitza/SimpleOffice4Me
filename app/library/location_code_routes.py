"""Location-code review and confirmation within the shared library inventory."""

from flask import abort, current_app, g, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from .location_codes import normalize_code
from .routes import _actor, _store, bp

TOKEN_MAX_AGE = 300
ACTIONS = {
    "create": "Neuen Code reservieren",
    "add": "Zusätzlich zuordnen",
    "transfer": "Von einem Standort umhängen",
    "deactivate": "Zuordnung deaktivieren",
    "reactivate": "Alte Zuordnung reaktivieren",
}


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="simpleoffice.library.location-code-confirm.v1")


def _admin():
    if not g.user or not g.user["is_admin"]:
        abort(403)


def _screen(code="", *, proposed=None, token="", error="", status=200):
    store = _store()
    locations, codes = store.location_code_inventory()
    rows = sorted(
        ((identifier, store.location_path(identifier, locations=locations)) for identifier in locations),
        key=lambda entry: (entry[1].casefold(), entry[0]),
    )
    selected = codes.get(code, {})
    memberships = {identifier: {"active": [], "inactive": []} for identifier in locations}
    for key, entry in codes.items():
        for identifier, active in entry.get("links", {}).items():
            if identifier in memberships:
                memberships[identifier]["active" if active is True else "inactive"].append(key)
    response = make_response(render_template(
        "library/location_codes.html", rows=rows, memberships=memberships,
        names=dict(rows), selected=selected, code=code, actions=ACTIONS,
        proposed=proposed, token=token, error=error,
        is_admin=bool(g.user and g.user["is_admin"]),
    ), status)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/locations/codes")
@login_required
def location_codes():
    submitted = request.args.get("code", "")
    if not submitted:
        return _screen()
    try:
        code = normalize_code(submitted)
    except ValueError as exc:
        return _screen(error=str(exc), status=400)
    return _screen(code)


@bp.post("/locations/codes/review")
@login_required
def review_location_code():
    _admin()
    code = ""
    try:
        code = normalize_code(request.form.get("code", ""))
        proposal = _store().plan_location_code_change(
            code, request.form.get("action", ""), request.form.get("target", ""), _actor(),
            source=request.form.get("source", ""),
        )
    except ValueError as exc:
        return _screen(code, error=str(exc), status=409)
    signed_fields = {key: proposal[key] for key in ("code", "action", "target", "source", "revision")}
    token = _signer().dumps({"actor": _actor(), "proposal": signed_fields})
    return _screen(code, proposed=proposal, token=token)


@bp.post("/locations/codes/confirm")
@login_required
def confirm_location_code():
    _admin()
    raw = request.form.get("confirmation", "")
    if len(raw) > 16000:
        abort(400)
    try:
        signed = _signer().loads(raw, max_age=TOKEN_MAX_AGE)
    except BadData:
        return _screen(error="Die Vorschau ist ungültig oder abgelaufen. Bitte erneut prüfen.", status=400)
    if signed.get("actor") != _actor():
        abort(403)
    proposal = signed["proposal"]
    try:
        _store().apply_location_code_change(
            proposal["code"], proposal["action"], proposal["target"], _actor(),
            source=proposal["source"], expected=proposal["revision"],
        )
    except ValueError as exc:
        return _screen(proposal["code"], error=str(exc), status=409)
    return redirect(url_for("library.location_codes", code=proposal["code"]), code=303)

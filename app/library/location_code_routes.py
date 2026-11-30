"""Location-code review and confirmation within the shared library inventory."""

from flask import abort, current_app, g, jsonify, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from .location_code_label import FORMATS, label_svg, validate_label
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


def _screen(code="", *, proposed=None, token="", error="", status=200, label=""):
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
        proposed=proposed, token=token, error=error, label_formats=FORMATS, label=label,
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
    kind = request.args.get("label", "")
    if kind:
        try:
            validate_label(code, kind)
        except ValueError as exc:
            return _screen(code, error=str(exc), status=400)
    return _screen(code, label=kind)


@bp.get("/locations/codes/label.svg")
@login_required
def location_code_label():
    try:
        kind = request.args.get("label", "")
        code = validate_label(request.args.get("code", ""), kind)
    except ValueError as exc:
        abort(400, description=str(exc))
    if _store().resolve_location_code(code)["status"] == "unknown":
        abort(404)
    response = make_response(label_svg(code, kind))
    response.headers.update({
        "Content-Type": "image/svg+xml; charset=utf-8",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
    })
    return response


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


def scan_location_result(store, value):
    resolution = store.resolve_location_code(value)
    status = resolution["status"]
    if status in {"shared", "inactive"}:
        choices = [{"location_id": key, "path": store.location_path(key)}
                   for key in resolution["active"]]
        response = jsonify(found=False, status=status, code=resolution["code"], choices=choices)
        response.status_code = 409
    else:
        row = store.find_location(value)
        response = (jsonify(found=True, status="single", location=row, path=store.location_path(row["location_id"]))
                    if row else jsonify(found=False, status="unknown", choices=[]))
        response.status_code = 200 if row else 404
    response.headers["Cache-Control"] = "private, no-store"
    return response

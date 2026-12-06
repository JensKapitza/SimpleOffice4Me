"""Authenticated review and confirmation of internal lot labor attribution."""

from itertools import islice
from uuid import uuid4

from flask import abort, current_app, g, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from ..contact_store import ContactStore
from ..lot_economics import BookedWork, Eur
from ..todo_store import TodoStore
from .lot_economics_routes import _amount
from .lot_labor import LotLabor, _uuid
from .lot_movements import LotMovementLog
from .routes import _objects, _root, _store, bp


def _actor():
    if not g.user or not g.user["is_admin"]:
        abort(403)
    return g.user["username"]


def _service():
    return LotLabor(_store(), TodoStore(_root()), _objects())


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="simpleoffice.lot-labor.confirm.v1")


def _pick(data):
    return tuple(_uuid(data.get(key, "")) for key in ("project", "task", "entry"))


def _lot(raw):
    return _objects().object(_uuid(raw))


def _recycler_label(contact_id, actor):
    contacts = ContactStore(_root())
    try:
        contact = contacts.get(contact_id, actor)
        if contacts.can_manage_contact(contact, actor):
            return contact.get("fields", {}).get("display_name") or "Kontakt ohne Bezeichnung"
    except (OSError, ValueError):
        return "Kontakt nicht verfügbar"
    return "Kontakt nicht verfügbar"


def _handoff_display(departure, actor):
    return {"id": departure["event_id"], "at": departure["at"], "returned": departure["returned"],
            "recipient": _recycler_label(departure["contact_id"], actor)}


def _response(*, code=200, **values):
    response = make_response(render_template("library/lot_labor.html", **values), code)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.get("/lots/labor")
@login_required
def lot_labor():
    actor = _actor()
    if not request.args.get("entry") and (request.args.get("project") or request.args.get("task")):
        try:
            project, task = (_uuid(request.args.get(key, "")) for key in ("project", "task"))
            raw_page = request.args.get("page", "1")
            if not raw_page.isascii() or not raw_page.isdecimal() or len(raw_page) > 3:
                raise ValueError("Invalid project time page")
            page_number = int(raw_page)
            entries, has_more = _service().time_page(project, task, page_number, actor=actor)
            if not entries:
                raise ValueError("Project time entries are not available")
        except ValueError:
            return _response(code=404, error="Für diese Aufgabe sind keine zugänglichen Zeitbuchungen auf dieser Seite verfügbar.")
        return _response(time_entries=entries, project=project, task=task, page_number=page_number, has_more=has_more)
    query = request.args.get("q", "")[:96]
    needle = query.casefold().strip()
    choices = list(islice(
        (item for item in _objects().iter_objects()
         if not needle or needle in item["name"].casefold() or needle in item["object_id"]),
        60,
    ))
    scheduled = chosen = None
    ids, rows, handoffs = (), [], []
    try:
        if request.args.get("entry"):
            ids = _pick(request.args)
            scheduled = _service().review(*ids, actor=actor)
        if request.args.get("lot"):
            chosen = _lot(request.args["lot"])
            rows = _service().for_lot(chosen["object_id"], actor=actor)
            handoffs = [_handoff_display(row, actor) for row in
                        LotMovementLog(_store()).recycling_handoffs(chosen["object_id"])]
    except ValueError:
        return _response(code=404, error="Die Zeitbuchung oder das Inventarobjekt ist nicht verfügbar.")
    return _response(scheduled=scheduled, ids=ids, chosen=chosen, rows=rows, choices=choices, query=query,
                     handoffs=handoffs, handoff_by_id={row["id"]: row for row in handoffs})


@bp.post("/lots/labor/review")
@login_required
def lot_labor_review():
    actor = _actor()
    service = _service()
    data = request.form
    try:
        chosen = _lot(data.get("lot", ""))
        lot_id = chosen["object_id"]
        handoff_values = data.getlist("handoff")
        if len(handoff_values) > 1:
            raise ValueError("One handoff per booking")
        handoff_id = handoff_values[0] if handoff_values else ""
        if data.get("operation") == "correct":
            if handoff_id:
                raise ValueError("Corrections keep their existing handoff")
            entry = _uuid(data.get("entry", ""))
            row = next((x for x in service.for_lot(lot_id, actor=actor) if x["status"] == "source-changed"
                        and x["record"]["entry_id"] == entry), None)
            if row is None:
                raise ValueError("No accessible correction")
            record = row["record"]
            handoff_id = record.get("handoff_id", "")
            ids = record["project_id"], record["task_id"], entry
            source = service.review(*ids, actor=actor)
            revisions = record.get("revisions", [])
            previous = revisions[-1]["source"] if revisions else record["source"]
            if source == previous or any(source[k] != previous[k] for k in ("date", "created_at", "created_by")):
                raise ValueError("Only duration may be corrected")
            rate = Eur(record["hourly_cents"])
            review = {"revision": len(revisions), "before_minutes": previous["minutes"], "correction": str(uuid4())}
        else:
            ids = _pick(data)
            source = service.review(*ids, actor=actor)
            rate = _amount(data.get("rate", "").strip())
            if not 0 <= rate.cents <= 10_000_000:
                raise ValueError("Out-of-range hourly rate")
            review = {}
        departure = service.handoff(lot_id, handoff_id)
        payload = {"actor": actor, "lot": lot_id, "ids": ids, "source": source, "cents": rate.cents, **review}
        if departure and not review:
            payload["handoff"] = departure["event_id"]
        return _response(chosen=chosen, preview=payload, token=_signer().dumps(payload),
                         preview_handoff=_handoff_display(departure, actor) if departure else None,
                         cost=BookedWork(source["minutes"], rate).cost())
    except ValueError:
        return _response(code=400, error="Bitte prüfe Inventarobjekt, Zeitbuchung und Kostensatz.")


@bp.post("/lots/labor/confirm")
@login_required
def lot_labor_confirm():
    actor = _actor()
    token = request.form.get("confirmation", "")
    if len(token) > 4000:
        abort(400)
    try:
        payload = _signer().loads(token, max_age=300)
    except BadData:
        return _response(code=400, error="Öffne eine neue Vorschau. Die Bestätigung ist ungültig oder abgelaufen.")
    if payload["actor"] != actor:
        abort(403)
    service = _service()
    try:
        if "correction" in payload:
            service.confirm_correction(payload["lot"], payload["ids"][-1], payload["correction"], actor=actor,
                                       reviewed=payload["source"], expected_revision=payload["revision"])
        else:
            service.confirm(payload["lot"], *payload["ids"], actor=actor, reviewed=payload["source"],
                            hourly_cents=payload["cents"], handoff_id=payload.get("handoff", ""))
    except ValueError:
        return _response(code=409, error="Diese Zuordnung ist bereits vergeben oder wurde seit der Vorschau geändert.")
    return redirect(url_for("library.lot_labor", lot=payload["lot"]), code=303)

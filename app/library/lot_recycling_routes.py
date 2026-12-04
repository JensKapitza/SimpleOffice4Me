"""Private, explicitly confirmed link to an existing recycler's evidence."""

from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
import re
from uuid import uuid4

from flask import abort, current_app, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from ..contact_store import ContactStore
from ..document_store import DocumentStore
from ..document_transfer_access import transferable
from .lot_movement_routes import _admin, _identifier
from .lot_movements import LotMovementLog, RETURN_REASONS
from .routes import _actor, _objects, _root, _store, bp

SHA256 = re.compile(r"[0-9a-f]{64}")


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="simpleoffice.library.recycling-review.v1")


def _contact(store, contact_id, actor):
    contact = store.get(contact_id, actor)
    if not store.can_manage_contact(contact, actor):
        raise ValueError("Recipient unavailable")
    return contact


def _evidence(store, item, document_id):
    if document_id not in item.get("document_ids", []):
        raise ValueError("Document must already be linked to the inventory object")
    document = store.get_document(document_id)
    if (document.get("document_id") != document_id or not transferable(document)
            or not SHA256.fullmatch(document.get("sha256") or "")):
        raise ValueError("Evidence unavailable")
    return document


def _display_contact(contact):
    return contact.get("fields", {}).get("display_name") or contact["contact_id"]


def _display_document(document):
    return Path(document.get("last_path") or "").name or document["document_id"]


def _respond(code=200, **values):
    response = make_response(render_template("library/lot_recycling.html", **values), code)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@bp.get("/lots/recycling")
@login_required
def lot_recycling():
    _admin()
    lot_ref = request.args.get("lot", "")[:96]
    if not lot_ref:
        return redirect(url_for("library.lot_movements"))
    try:
        lot_id = _identifier(lot_ref)
        item = _objects().object(lot_id)
        lot = LotMovementLog(_store()).describe(lot_id)
    except ValueError:
        abort(404)
    actor = _actor()
    contacts, documents = ContactStore(_root()), DocumentStore(_root())
    receipt = lot["recycling_receipt"]
    if receipt:
        current = None
        try:
            contact = _contact(contacts, receipt["contact_id"], actor)
            document = _evidence(documents, item, receipt["document_id"])
            if document["sha256"] == receipt["document_sha256"]:
                current = (_display_contact(contact), _display_document(document))
        except ValueError:
            pass
        safe = {key: receipt[key] for key in ("at", "actor")} if current else {}
        return _respond(item=item, lot=lot_id, recorded=True, receipt=safe, current=current)
    if lot["spent"]:
        return _respond(item=item, lot=lot_id, error="Ein bereits aufgeteiltes Los kann nicht als Ganzes übergeben werden.")
    query = request.args.get("q", "")[:96].casefold().strip()
    candidates = ((row["contact_id"], _display_contact(row)) for row in contacts.contacts(actor)
                  if contacts.can_manage_contact(row, actor) and query in _display_contact(row).casefold())
    docs = []
    for doc_id in islice(item.get("document_ids", []), 80):
        try:
            docs.append((doc_id, _display_document(_evidence(documents, item, doc_id))))
        except ValueError:
            continue
    return _respond(item=item, lot=lot_id, contacts=list(islice(candidates, 60)), docs=docs, query=query)


@bp.post("/lots/recycling/review")
@login_required
def lot_recycling_review():
    _admin()
    actor = _actor()
    try:
        lot_id = _identifier(request.form.get("lot", "")[:96])
        item = _objects().object(lot_id)
        lot = LotMovementLog(_store()).describe(lot_id)
        if lot["spent"] or lot["recycling_receipt"]:
            raise ValueError("No outstanding transfer evidence")
        contact = _contact(ContactStore(_root()), request.form.get("contact", "")[:96], actor)
        document = _evidence(DocumentStore(_root()), item, request.form.get("document", "")[:96])
    except ValueError:
        return _respond(400, error="Auswahl oder Berechtigung ist nicht mehr gültig.")
    payload = {"operation": "recycling", "event": str(uuid4()), "actor": actor, "lot": lot_id,
               "reference": lot["mass"]["reference"], "contact": contact["contact_id"],
               "document": document["document_id"], "digest": document["sha256"]}
    return _respond(item=item, lot=lot_id, token=_signer().dumps(payload),
                    preview=(_display_contact(contact), _display_document(document)))


@bp.post("/lots/recycling/confirm")
@login_required
def lot_recycling_confirm():
    _admin()
    actor = _actor()
    raw = request.form.get("confirmation", "")
    if len(raw) > 4000:
        abort(400)
    try:
        data = _signer().loads(raw, max_age=300)
    except BadData:
        return _respond(400, error="Die Vorschau ist ungültig oder abgelaufen.")
    if data.get("operation") != "recycling" or data.get("actor") != actor:
        abort(403)
    try:
        item = _objects().object(data["lot"])
        _contact(ContactStore(_root()), data["contact"], actor)
        document = _evidence(DocumentStore(_root()), item, data["document"])
        if document["sha256"] != data["digest"]:
            raise ValueError("Evidence changed")
        LotMovementLog(_store()).record_recycling_receipt(
            data["event"], data["lot"], data["contact"], data["document"], data["digest"],
            actor=actor, at=datetime.now(timezone.utc), expected_reference=data["reference"],
        )
    except ValueError:
        return _respond(409, error="Los oder Nachweis haben sich geändert. Erstelle eine neue Vorschau.")
    return redirect(url_for("library.lot_recycling", lot=data["lot"]), code=303)


@bp.get("/lots/recycling/pickup")
@login_required
def lot_recycling_pickup():
    _admin()
    lot_ref = request.args.get("lot", "")[:96]
    if not lot_ref:
        return redirect(url_for("library.lot_movements"))
    try:
        lot_id = _identifier(lot_ref)
        item = _objects().object(lot_id)
        lot = LotMovementLog(_store()).describe(lot_id)
    except ValueError:
        abort(404)
    contacts, actor = ContactStore(_root()), _actor()
    query = request.args.get("q", "")[:96].casefold().strip()
    candidates = ((row["contact_id"], _display_contact(row)) for row in contacts.contacts(actor)
                  if contacts.can_manage_contact(row, actor) and query in _display_contact(row).casefold())
    if lot["handoff"]:
        status = "Die tatsächliche Abgabe ist bereits erfasst."
    elif lot["spent"]:
        status = "Dieses Los wurde bereits aufgeteilt. Wähle ein noch vorhandenes Teillos."
    elif lot["assigned_location"]:
        status = "Entnimm das Los zuerst mit dem vorhandenen Lager-Scanner. Erst dann bestätige hier die Übergabe."
    else:
        status = ""
    return _respond(item=item, lot=lot_id, pickup=True, pickup_status=status,
                    contacts=list(islice(candidates, 60)), query=query)


@bp.post("/lots/recycling/pickup/review")
@login_required
def lot_recycling_pickup_review():
    _admin()
    actor = _actor()
    try:
        lot_id = _identifier(request.form.get("lot", "")[:96])
        item = _objects().object(lot_id)
        contact = _contact(ContactStore(_root()), request.form.get("contact", "")[:96], actor)
        log = LotMovementLog(_store())
        revision = log.preview_handoff(lot_id, contact["contact_id"])
    except ValueError:
        return _respond(409, error="Los oder Kontakt sind nicht verfügbar. Prüfe Entnahme, Bestand und Empfänger.")
    payload = {"operation": "pickup", "event": str(uuid4()), "actor": actor, "lot": lot_id,
               "contact": contact["contact_id"], "revision": revision}
    return _respond(item=item, lot=lot_id, pickup=True, pickup_preview=_display_contact(contact),
                    token=_signer().dumps(payload))


@bp.post("/lots/recycling/pickup/confirm")
@login_required
def lot_recycling_pickup_confirm():
    _admin()
    actor = _actor()
    raw = request.form.get("confirmation", "")
    if len(raw) > 4000:
        abort(400)
    try:
        data = _signer().loads(raw, max_age=300)
    except BadData:
        return _respond(400, error="Die Vorschau ist ungültig oder abgelaufen.")
    if data.get("operation") != "pickup" or data.get("actor") != actor:
        abort(403)
    try:
        _identifier(data["lot"])
        _contact(ContactStore(_root()), data["contact"], actor)
        LotMovementLog(_store()).confirm_handoff(
            data["event"], data["lot"], data["contact"], actor=actor,
            at=datetime.now(timezone.utc), expected=data["revision"],
        )
    except ValueError:
        return _respond(409, error="Los oder Standort haben sich geändert. Erstelle eine neue Vorschau.")
    return redirect(url_for("library.lot_movements", lot=data["lot"]), code=303)


@bp.post("/lots/recycling/return/review")
@login_required
def lot_recycling_return_review():
    _admin()
    actor = _actor()
    try:
        lot_id = _identifier(request.form.get("lot", "")[:96])
        item = _objects().object(lot_id)
        departure = LotMovementLog(_store()).describe(lot_id)["handoff"]
        reason = request.form.get("reason", "")[:64]
        if not departure or reason not in RETURN_REASONS:
            raise ValueError("Missing return reason or active handoff")
        contact = _contact(ContactStore(_root()), departure["contact_id"], actor)
    except ValueError:
        return _respond(409, error="Prüfe Übergabe, Kontaktberechtigung und Rücknahmegrund.")
    payload = {"operation": "return", "event": str(uuid4()), "actor": actor, "lot": lot_id,
               "contact": contact["contact_id"], "handoff": departure["event_id"], "reason": reason}
    return _respond(item=item, lot=lot_id, return_preview=True, reason=RETURN_REASONS[reason],
                    returned_from=_display_contact(contact), token=_signer().dumps(payload))


@bp.post("/lots/recycling/return/confirm")
@login_required
def lot_recycling_return_confirm():
    _admin()
    actor = _actor()
    raw = request.form.get("confirmation", "")
    if len(raw) > 4000:
        abort(400)
    try:
        data = _signer().loads(raw, max_age=300)
    except BadData:
        return _respond(400, error="Die Vorschau ist ungültig oder abgelaufen.")
    if data.get("operation") != "return" or data.get("actor") != actor:
        abort(403)
    try:
        _identifier(data["lot"])
        _contact(ContactStore(_root()), data["contact"], actor)
        LotMovementLog(_store()).confirm_return(
            data["event"], data["lot"], actor=actor, at=datetime.now(timezone.utc),
            expected_handoff=data["handoff"], reason=data["reason"],
        )
    except ValueError:
        return _respond(409, error="Die Übergabe ist nicht mehr aktuell. Erstelle eine neue Vorschau.")
    return redirect(url_for("library.lot_movements", lot=data["lot"]), code=303)

"""Admin-reviewed inventory lot evidence; no invoice or physical stock writes."""

from datetime import datetime, timezone
from heapq import nsmallest
from itertools import islice
from uuid import uuid4

from flask import abort, current_app, g, make_response, redirect, render_template, request, url_for
from itsdangerous import BadData, URLSafeTimedSerializer

from ..auth import login_required
from .lot_mass_balance import Mass, net_grams, receipt_variance
from .lot_movements import (
    INCIDENT_OUTCOMES, INCIDENT_REASONS, LotMovementLog, RETURN_REASONS, _make_mass, _mass_record, validate_incident,
)
from .routes import _actor, _objects, _store, bp

SOURCE_LABELS = {"entered": "Eingegeben", "weighed": "Gewogen", "estimated": "Geschätzt", "calculated": "Berechnet"}


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="simpleoffice.library.lot-review.v1")


def _admin():
    if not g.user or not g.user["is_admin"]:
        abort(403)


def _identifier(value):
    clean = str(value or "").strip()
    found = _objects().object(clean)
    return found["object_id"]


def _lot_choice(item):
    """Human label plus the existing immutable reference used in form values."""
    fields = {key.casefold(): value for key, value in item.get("fields", {}).items()}
    lot_number = next((fields[key].strip()[:80] for key in ("losnummer", "chargennummer", "lot_number")
                       if isinstance(fields.get(key), str) and fields[key].strip()), "")
    number = item["sequence_id"]
    label = f"{item['name']} · #{number}" if number else item["name"]
    return {"object_id": item["object_id"], "name": item["name"], "number": number,
            "lot_number": lot_number, "label": f"{label} · Los {lot_number}" if lot_number else label}


def _inventory_matches(query):
    folded = query.casefold()
    if not folded:
        return [], False

    def rank(item):
        name = item["name"].casefold()
        sequence = str(item.get("sequence_id") or "")
        exact_id = folded in (item["object_id"], item.get("display_id"), sequence, "#" + sequence)
        lot = _lot_choice(item)["lot_number"].casefold()
        if exact_id or folded in name or folded in lot:
            return (0 if exact_id else 1 if name == folded else 2, name, item["object_id"])
        return None

    def matches():
        for item in _objects().iter_objects():
            key = rank(item)
            if key is not None:
                yield key, _lot_choice(item)

    results = nsmallest(26, matches(), key=lambda entry: entry[0])
    return [entry[1] for entry in results[:25]], len(results) > 25


def _screen(*, lot_id="", preview=None, token="", error="", status=200, incident_search=None, focus=None):
    query = request.args.get("q", "")[:96].strip() if request.method == "GET" else ""
    matches, more = _inventory_matches(query)
    objects = matches if query else [_lot_choice(item) for item in islice(_objects().iter_objects(), 120)]
    picks = {}
    selected = None
    references = (request.args if request.method == "GET" else
                  {**request.form, "receipt": request.form.get("lot", "")}
                  if request.form.get("operation") == "receipt" else request.form)
    for field in ("receipt", "target_a", "target_b"):
        reference = references.get(field, "")[:96]
        if reference:
            try:
                picks[field] = _lot_choice(_objects().object(reference))
            except ValueError:
                error = error or "Das ausgewählte Inventarobjekt ist nicht mehr verfügbar."
    found = None
    timeline_names = {}
    if lot_id:
        try:
            selected = _lot_choice(_objects().object(lot_id))
            lot_id = selected["object_id"]
            page = request.args.get("timeline", "")[:6] if request.method == "GET" else ""
            timeline_page = int(page) if page.isascii() and page.isdecimal() else None
            event_view = request.args.get("events") if request.method == "GET" else None
            incidents_only = event_view in {"incidents", "unreviewed"}

            found = LotMovementLog(_store()).describe(
                lot_id, timeline_page=timeline_page or (1 if incidents_only else None), incidents_only=incidents_only,
                unreviewed_only=event_view == "unreviewed", focus=focus)
            if found["timeline"]:
                objects_store = _objects()
                visible_lots = {row["lot_id"] for row in found["timeline"]["rows"]}
                visible_lots.add(found["timeline"]["root_id"])
                for related in visible_lots:
                    try:
                        item = objects_store.object(related)
                    except ValueError:
                        continue
                    timeline_names[related] = {"name": item["name"], "number": item["display_id"]}
        except ValueError:
            if focus is not None:
                abort(404)
            error = error or "Zu diesem Objekt sind keine Chargenvorgänge erfasst."
    choices = {item["object_id"]: item for item in objects}
    for item in (*picks.values(), selected):
        if item:
            choices.setdefault(item["object_id"], item)
    response = make_response(render_template(
        "library/lot_movements.html", choices=sorted(choices.values(),
            key=lambda item: (item["name"].casefold(), item["number"])),
        lot_id=lot_id, selected_lot=selected, found=found, preview=preview,
        token=token, error=error, labels=SOURCE_LABELS, return_reasons=RETURN_REASONS,
        query=query, matches=matches, more=more, picks=picks, timeline_names=timeline_names,
        incident_reasons=INCIDENT_REASONS, incident_outcomes=INCIDENT_OUTCOMES, incident_search=incident_search,
    ), status)
    response.headers["Cache-Control"] = "private, no-store"
    if incident_search is not None or focus is not None:
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _reading(raw, provenance, reference):
    return Mass(net_grams(str(raw).strip(), "kg"), provenance, reference)


@bp.get("/lots")
@login_required
def lot_movements():
    _admin()
    lot_id = request.args.get("lot", "")
    focus = request.args.get("incident")
    if focus is not None and (not 1 <= len(lot_id) <= 96 or not 1 <= len(focus) <= 96
                              or any(len(request.args.getlist(key)) != 1 for key in ("lot", "incident"))):
        abort(404)
    return _screen(lot_id=lot_id[:96], focus=focus)


@bp.post("/lots/incidents/find")
@login_required
def lot_incident_search():
    _admin()
    submitted = request.form.getlist("case_reference")
    cursors = request.form.getlist("after")
    search = {"rows": [], "next_after": None, "error": ""}
    try:
        if len(submitted) + len(cursors) != 1:
            raise ValueError("Ein internes Aktenzeichen suchen oder genau eine Ergebnisseite öffnen.")
        log = LotMovementLog(_store())
        rows, more = log.find_incidents(submitted[0].strip()) if submitted else log.find_incidents(after=cursors[0])
    except ValueError as exc:
        search["error"] = str(exc)
        return _screen(incident_search=search, status=400)
    objects = _objects()
    for row in rows:
        try:
            item = objects.object(row["lot_id"])
        except ValueError:
            continue
        search["rows"].append({**row, "number": item["display_id"], "name": item["name"]})
    search["next_after"] = rows[-1]["event_id"] if more else None
    return _screen(incident_search=search)


@bp.post("/lots/review")
@login_required
def lot_movement_review():
    _admin()
    data = request.form
    actor, event_id, at = _actor(), str(uuid4()), datetime.now(timezone.utc)
    operation = data.get("operation", "")
    lot_id = ""
    try:
        lot_id = _identifier(data.get("lot"))
        source_name = _lot_choice(_objects().object(lot_id))["label"]
        payload = {"actor": actor, "id": event_id, "lot": lot_id, "operation": operation}
        if operation == "receipt":
            ordered = _reading(data.get("ordered", ""), "entered", event_id + ":order")
            delivered = _reading(data.get("delivered", ""), "weighed", event_id + ":receipt")
            if delivered.grams <= 0:
                raise ValueError("Der Wareneingang benötigt ein positives Gewicht.")
            checked = receipt_variance(ordered, delivered)
            payload.update(ordered=_mass_record(ordered), delivered=_mass_record(delivered))
            preview = {"operation": operation, "source_name": source_name, "ordered": ordered.grams,
                       "outputs": [("Wareneingang", _mass_record(delivered))],
                       "difference": checked.difference_grams, "allowed": True,
                       "note": "Innerhalb der Toleranz." if checked.within_tolerance else "Bestellung und Wareneingang weichen ab."}
        elif operation == "split":
            outputs = []
            for slot in ("a", "b"):
                target = _identifier(data.get("target_" + slot))
                raw = data.get("weight_" + slot, "").strip()
                outputs.append((target, _reading(raw, "weighed", event_id + ":" + slot) if raw else None))
            checked, revision = LotMovementLog(_store()).preview_split(lot_id, outputs, actor=actor, at=at)
            payload.update(outputs=[(target, _mass_record(mass) if mass else None) for target, mass in outputs],
                           revision=revision)
            allowed = checked.status in {"within_tolerance", "calculated_pending_measurement"}
            preview = {"operation": operation, "source_name": source_name,
                       "outputs": [(_lot_choice(_objects().object(target))["label"], _mass_record(mass) if mass else None)
                                   for target, mass in checked.outputs],
                       "difference": checked.difference_grams, "allowed": allowed,
                       "note": ("Berechneter Rest ist keine unabhängige Messung." if checked.status == "calculated_pending_measurement"
                                else "Gewicht innerhalb der Toleranz." if allowed else "Vor dem Buchen Gewichte prüfen.")}
        elif operation == "measurement":
            lot = LotMovementLog(_store()).describe(lot_id)
            before = lot["mass"]
            if lot["spent"] or before["provenance"] != "calculated":
                raise ValueError("Nur ein aktives Los mit berechnetem Gewicht kann nachgewogen werden.")
            measured = _reading(data.get("measured", ""), "weighed", event_id + ":measurement")
            payload.update(measured=_mass_record(measured), reference=before["reference"])
            preview = {"operation": operation, "source_name": source_name,
                       "outputs": [("Bisher", before), ("Nachgewogen", _mass_record(measured))],
                       "difference": measured.grams - before["grams"], "allowed": True,
                       "note": "Die ursprüngliche Berechnung bleibt erhalten. Die Wiegung ändert keine Lagerorte."}
        elif operation == "incident":
            LotMovementLog(_store()).describe(lot_id)
            reason, reference = data.get("reason", ""), data.get("case_reference", "").strip()
            if len(data.getlist("reason")) != 1 or len(data.getlist("case_reference")) > 1:
                raise ValueError("Bitte genau einen Grund und höchstens ein Aktenzeichen angeben.")
            validate_incident(reason, reference)
            payload.update(reason=reason, case_reference=reference)
            preview = {"operation": operation, "source_name": source_name, "allowed": True,
                       "note": "Gemeldet, nicht als Verlust oder Schaden bestätigt. Der Bestand bleibt unverändert.",
                       "difference": None, "outputs": [],
                       "incident": {"reason": INCIDENT_REASONS[reason], "reference": reference}}
        elif operation == "incident-review":
            if any(len(data.getlist(field)) != 1 for field in ("incident", "outcome")):
                raise ValueError("Bitte genau einen Hinweis und ein Prüfergebnis wählen.")
            incident_id, outcome = data["incident"], data["outcome"]
            if outcome not in INCIDENT_OUTCOMES:
                raise ValueError("Bitte ein Prüfergebnis auswählen.")
            report, prior = LotMovementLog(_store()).incident_for_review(lot_id, incident_id)
            if prior and prior["outcome"] == outcome:
                raise ValueError("Dieses Ergebnis wurde bereits festgehalten.")
            payload.update(incident=incident_id, outcome=outcome, expected=(prior or {}).get("event_id"))
            preview = {"operation": operation, "source_name": source_name, "allowed": True,
                       "note": "Das Ergebnis ergänzt die Historie. Menge, Ort und Buchhaltung bleiben unverändert.",
                       "difference": None, "incident": {"reason": INCIDENT_REASONS[report["reason"]],
                       "reference": report["case_reference"], "outcome": INCIDENT_OUTCOMES[outcome],
                       "previous": INCIDENT_OUTCOMES[prior["outcome"]] if prior else None}}
        else:
            raise ValueError("Unbekannter Vorgang.")
    except ValueError as exc:
        return _screen(lot_id=lot_id if operation == "split" else "", error=str(exc), status=400)
    token = _signer().dumps(payload) if preview["allowed"] else ""
    return _screen(lot_id=lot_id if operation != "receipt" else "", preview=preview, token=token)


@bp.post("/lots/confirm")
@login_required
def lot_movement_confirm():
    _admin()
    raw = request.form.get("confirmation", "")
    if len(raw) > 16000:
        abort(400)
    try:
        payload = _signer().loads(raw, max_age=300)
    except BadData:
        return _screen(error="Die Vorschau ist ungültig oder abgelaufen.", status=400)
    if payload["actor"] != _actor():
        abort(403)
    at = datetime.now(timezone.utc)
    log = LotMovementLog(_store())
    try:
        lot = _identifier(payload["lot"])
        if payload["operation"] == "receipt":
            log.confirm_receipt(payload["id"], lot, _make_mass(payload["ordered"]), _make_mass(payload["delivered"]),
                                actor=_actor(), at=at)
        elif payload["operation"] == "split":
            outputs = [(_identifier(target), _make_mass(mass) if mass else None) for target, mass in payload["outputs"]]
            log.confirm_split(payload["id"], lot, outputs, actor=_actor(), at=at, expected=payload["revision"])
        elif payload["operation"] == "measurement":
            log.confirm_measurement(payload["id"], lot, _make_mass(payload["measured"]), actor=_actor(),
                                    at=at, expected_reference=payload["reference"])
        elif payload["operation"] == "incident":
            log.confirm_incident(payload["id"], lot, payload["reason"], payload["case_reference"],
                                 actor=_actor(), at=at)
        elif payload["operation"] == "incident-review":
            log.confirm_incident_review(payload["id"], lot, payload["incident"], payload["outcome"],
                                        actor=_actor(), at=at, expected=payload["expected"])
        else:
            abort(400)
    except ValueError as exc:
        return _screen(error=str(exc), status=409)
    if payload["operation"] == "incident":
        return redirect(url_for("library.lot_movements", lot=lot, timeline=1, _anchor="lot-chain-timeline"), code=303)
    if payload["operation"] == "incident-review":
        return redirect(url_for("library.lot_movements", lot=lot, events="incidents", _anchor="lot-chain-timeline"), code=303)
    return redirect(url_for("library.lot_movements", lot=lot), code=303)

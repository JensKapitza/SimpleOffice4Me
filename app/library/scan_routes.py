"""HTTP workflow for resumable physical-library bulk scan sessions."""
from __future__ import annotations

from flask import g, jsonify, request, url_for

from ..auth import login_required
from ..translations import translate
from .routes import _actor, _objects, _root, _store, assign_object_to_location, bp
from .scan_resolution import exact_scan_items, own_scan_choices
from .scan_sessions import ScanSessionStore


def _sessions() -> ScanSessionStore:
    return ScanSessionStore(_root())


def _tr(key: str) -> str:
    language = getattr(g, "language", "de")
    return translate(language, key)


@bp.route("/scan-session", methods=["GET", "POST"])
@login_required
def scan_session():
    """Return or explicitly transition the current user's bulk-scan session."""
    sessions = _sessions()
    if request.method == "GET":
        return jsonify({"ok": True, "session": sessions.get(_actor())})
    action = request.form.get("action", "").strip().casefold()
    try:
        if action == "start":
            location = _store().location(request.form.get("location_id", ""))
            current = sessions.start(
                _actor(), location["location_id"], _store().location_path(location["location_id"]),
            )
        else:
            current = sessions.transition(_actor(), action)
    except ValueError:
        return jsonify({"ok": False, "error": _tr("library.scan_session.error.transition")}), 409
    return jsonify({"ok": True, "session": current})


def _requested_session(location_id: str) -> tuple[dict | None, str, str]:
    session_id = request.form.get("scan_session_id", "").strip()
    scan_id = request.form.get("scan_id", "").strip()
    if not session_id:
        return None, session_id, scan_id
    current = _sessions().get(_actor())
    valid = (
        isinstance(current, dict)
        and current.get("session_id") == session_id
        and current.get("status") == "active"
        and current.get("location_id") == location_id
        and scan_id
        and len(scan_id) <= 64
    )
    if not valid:
        raise ValueError("Scan-Sitzung ist nicht aktiv oder gehört zu einem anderen Standort.")
    return current, session_id, scan_id


@bp.post("/assign")
@login_required
def assign_book():
    code = request.form.get("book_code", "").strip()
    location_id = request.form.get("location_id", "").strip()
    try:
        current, session_id, scan_id = _requested_session(location_id)
    except ValueError:
        return jsonify({"ok": False, "error": _tr("library.scan_session.error.invalid")}), 409
    if current and scan_id in current.get("processed_scan_ids", []):
        return jsonify({"ok": True, "replayed": True, "scan_session": current})

    matches = exact_scan_items(_objects(), code)
    chosen = request.form.get("selected_copy_id", "").strip()
    if len(matches) > 1 or chosen:
        choices = own_scan_choices(_store(), matches, _actor())
        allowed = {row["object_id"] for row in choices}
        item = next((row for row in matches if row["object_id"] == chosen), None)
        if not current or len(matches) < 2 or chosen not in allowed or item is None:
            return jsonify({"ok": False, "ambiguous": True, "choices": choices,
                            "error": _tr("library.scan_session.error.ambiguous")}), 409
    else:
        item = matches[0] if matches else None
    if item is None:
        payload = {
            "ok": False,
            "not_found": True,
            "error": _tr("library.scan_session.error.book_missing"),
            "capture_url": url_for("inventory.index", barcode=code, book="1",
                                   library_location=location_id, library_return="1"),
        }
        if current is not None:
            payload["scan_session"] = _sessions().record(
                _actor(), session_id=session_id, scan_id=scan_id,
                location_id=location_id, outcome="missing",
            )
        return jsonify(payload), 404

    previous = _store().assignment(item["object_id"])
    try:
        result = assign_object_to_location(item["object_id"], location_id, _actor(), scanned=code)
    except (OSError, ValueError):
        payload = {"ok": False, "error": _tr("library.scan_session.error.assignment")}
        if current is not None:
            payload["scan_session"] = _sessions().record(
                _actor(), session_id=session_id, scan_id=scan_id,
                location_id=location_id, outcome="error",
                display_id=item.get("display_id", ""), name=item.get("name", ""),
            )
        return jsonify(payload), 400

    updated = result["item"]
    duplicate = bool(previous and previous.get("location_id") == location_id)
    recorded = None
    if current is not None:
        recorded = _sessions().record(
            _actor(), session_id=session_id, scan_id=scan_id,
            location_id=location_id, outcome="duplicate" if duplicate else "assigned",
            display_id=updated.get("display_id", ""), name=updated.get("name", ""),
        )
    return jsonify({
        "ok": True,
        "object_id": updated["object_id"],
        "display_id": updated.get("display_id", ""),
        "name": updated.get("name", ""),
        "duplicate": duplicate,
        "scan_session": recorded,
        "location": result["location"],
        "location_path": result["location_path"],
        "detail_url": url_for("inventory.item_detail", object_id=updated["object_id"]),
    })

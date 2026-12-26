"""HTTP workflow for resumable physical-library bulk scan sessions."""
from __future__ import annotations

import hmac
import json

from flask import current_app, g, jsonify, request, url_for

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


def _recent_rows(current: dict) -> list[dict]:
    recent = current.get("recent")
    return [row for row in recent if isinstance(row, dict)] if isinstance(recent, list) else []


def _public_session(current: dict | None) -> dict | None:
    if current is None:
        return None
    return {**current, "recent": [
        {key: value for key, value in row.items() if key != "request_fingerprint"}
        for row in _recent_rows(current)
    ]}


@bp.route("/scan-session", methods=["GET", "POST"])
@login_required
def scan_session():
    """Return or explicitly transition the current user's bulk-scan session."""
    sessions = _sessions()
    if request.method == "GET":
        return jsonify({"ok": True, "session": _public_session(sessions.get(_actor()))})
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
    return jsonify({"ok": True, "session": _public_session(current)})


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


def _request_fingerprint(session_id: str, scan_id: str, location_id: str, code: str, chosen: str) -> str:
    """Bind the ACK to the exact input without storing a barcode or copy ID."""
    key = current_app.secret_key
    if isinstance(key, str):
        key = key.encode("utf-8")
    if not key:
        raise ValueError("Missing server key")
    payload = json.dumps([session_id, scan_id, location_id, code, chosen],
                         ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hmac.digest(key, b"simpleoffice-library-scan-ack-v1\x00" + payload, "sha256").hex()


def _missing_book_payload(code: str, location_id: str) -> dict:
    return {"ok": False, "not_found": True,
            "error": _tr("library.scan_session.error.book_missing"),
            "capture_url": url_for("inventory.index", barcode=code, book="1",
                                   library_location=location_id, library_return="1")}


def _replay_scan(current, scan_id, fingerprint, code, location_id):
    recent = next((row for row in _recent_rows(current) if row.get("scan_id") == scan_id), None)
    previous = recent.get("request_fingerprint", "") if recent else ""
    if (not isinstance(previous, str) or len(previous) != 64 or not previous.isascii()
            or not hmac.compare_digest(previous, fingerprint)):
        return jsonify({"ok": False, "replay_unknown": True, "scan_session": _public_session(current),
                        "error": _tr("library.scan_session.error.replay_unknown")}), 409
    outcome = recent.get("outcome")
    if outcome == "missing":
        return jsonify({**_missing_book_payload(code, location_id), "replayed": True, "scan_session": _public_session(current)}), 404
    if outcome == "error":
        return jsonify({"ok": False, "replayed": True, "scan_session": _public_session(current),
                        "error": _tr("library.scan_session.error.assignment")}), 400
    if outcome in {"assigned", "duplicate"}:
        return jsonify({"ok": True, "replayed": True, "scan_session": _public_session(current)})
    return jsonify({"ok": False, "replay_unknown": True, "scan_session": _public_session(current),
                    "error": _tr("library.scan_session.error.replay_unknown")}), 409


@bp.post("/assign")
@login_required
def assign_book():
    code = request.form.get("book_code", "").strip()
    location_id = request.form.get("location_id", "").strip()
    try:
        current, session_id, scan_id = _requested_session(location_id)
    except ValueError:
        return jsonify({"ok": False, "error": _tr("library.scan_session.error.invalid")}), 409
    chosen = request.form.get("selected_copy_id", "").strip()
    fingerprint = _request_fingerprint(session_id, scan_id, location_id, code, chosen) if current else ""
    if current and scan_id in current.get("processed_scan_ids", []):
        return _replay_scan(current, scan_id, fingerprint, code, location_id)

    matches = exact_scan_items(_objects(), code)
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
        payload = _missing_book_payload(code, location_id)
        if current is not None:
            payload["scan_session"] = _public_session(_sessions().record(
                _actor(), session_id=session_id, scan_id=scan_id,
                location_id=location_id, outcome="missing", request_fingerprint=fingerprint,
            ))
        return jsonify(payload), 404

    previous = _store().assignment(item["object_id"])
    try:
        result = assign_object_to_location(item["object_id"], location_id, _actor(), scanned=code)
    except (OSError, ValueError):
        payload = {"ok": False, "error": _tr("library.scan_session.error.assignment")}
        if current is not None:
            payload["scan_session"] = _public_session(_sessions().record(
                _actor(), session_id=session_id, scan_id=scan_id,
                location_id=location_id, outcome="error", request_fingerprint=fingerprint,
                display_id=item.get("display_id", ""), name=item.get("name", ""),
            ))
        return jsonify(payload), 400

    updated = result["item"]
    duplicate = bool(previous and previous.get("location_id") == location_id)
    recorded = None
    if current is not None:
        recorded = _sessions().record(
            _actor(), session_id=session_id, scan_id=scan_id,
            location_id=location_id, outcome="duplicate" if duplicate else "assigned",
            request_fingerprint=fingerprint,
            display_id=updated.get("display_id", ""), name=updated.get("name", ""),
        )
    return jsonify({
        "ok": True,
        "object_id": updated["object_id"],
        "display_id": updated.get("display_id", ""),
        "name": updated.get("name", ""),
        "duplicate": duplicate,
        "scan_session": _public_session(recorded),
        "location": result["location"],
        "location_path": result["location_path"],
        "detail_url": url_for("inventory.item_detail", object_id=updated["object_id"]),
    })

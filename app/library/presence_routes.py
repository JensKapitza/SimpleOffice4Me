"""Explicit authenticated take and return observations for physical copies."""

from flask import abort, jsonify, make_response, render_template, request

from ..access_control import is_admin
from ..auth import login_required
from .presence import PresenceRefused, exact_copy_id
from .routes import _actor, _objects, _store, bp


@bp.route("/presence", methods=("GET", "POST"))
@login_required
def physical_copy_presence():
    # This initial operator workflow exposes the shared movement list only to admins.
    if not is_admin():
        abort(403)
    library = _store()
    result = None
    code = 200
    if request.method == "POST":
        raw = request.get_json(silent=True) if request.is_json else request.form
        valid_keys = {"object_id", "box_code", "movement_id", "action", "_csrf_token"}
        if raw is None or not hasattr(raw, "get") or set(raw) - valid_keys:
            abort(400)
        if not request.is_json and any(len(raw.getlist(key)) != 1 for key in raw):
            abort(400)
        try:
            identifier = exact_copy_id(raw.get("object_id"))
            try:
                item = _objects().object(identifier)
            except ValueError as exc:
                raise PresenceRefused("invalid_copy") from exc
            if item.get("object_id") != identifier or item.get("status") == "archived":
                raise PresenceRefused("invalid_copy")
            result = library.observe_presence(
                identifier, raw.get("box_code"), raw.get("action"), raw.get("movement_id", ""), _actor()
            )
            if result["status"] == "wrong_box":
                code = 409
        except PresenceRefused as exc:
            result = {"status": str(exc)}
            code = 409 if str(exc) == "stale_movement" else 400
    if request.is_json or request.accept_mimetypes.best == "application/json":
        reply = jsonify(result=result) if result else jsonify(pending=library.pending_presence())
    else:
        # Location names are for display only. The actual comparison uses stable IDs.
        locations = {row["location_id"]: row for row in library.locations()}
        pending = library.pending_presence()
        history = library.recent_presence()
        titles = {}
        for row in pending + history:
            object_id = row["object_id"]
            if object_id not in titles:
                try:
                    titles[object_id] = _objects().object(object_id).get("name") or object_id
                except ValueError:
                    titles[object_id] = object_id
            row["title"] = titles[object_id]
        location_ids = {row["expected_location_id"] for row in pending}
        location_ids.update(row["location_id"] for row in history)
        if result and result["status"] == "wrong_box":
            location_ids.add(result["expected_location_id"])
        paths = {key: library.location_path(key, locations=locations) for key in location_ids}
        reply = make_response(render_template("library/presence.html", result=result, pending=pending,
                                             history=history, location_paths=paths))
    reply.headers["Cache-Control"] = "no-store"
    return reply, code

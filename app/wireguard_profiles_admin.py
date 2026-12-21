"""Admin-only, non-activating WireGuard profile preview and export."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from flask import Blueprint, abort, current_app, g, make_response, render_template, request, send_file

from .access_control import audit
from .mini_services_admin import admin_required
from .wireguard_profile import (
    EDITABLE_INTERFACE,
    EDITABLE_PEER,
    MAX_PROFILE_BYTES,
    DraftStore,
    ParsedProfile,
    ProfileError,
    parse_profile,
    update_profile,
)

bp = Blueprint("wireguard_profiles_admin", __name__, url_prefix="/admin/mini-services/wireguard-profiles")


def _drafts() -> DraftStore:
    return DraftStore(Path(current_app.instance_path) / "wireguard-profile-drafts")


def _response(**context):
    response = make_response(render_template("admin/wireguard_profiles.html", **context))
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    return response


def _view(profile: ParsedProfile, draft_id: str, *, error: str = "", values=None):
    values = values or {"interface": dict(profile.interface),
                        "peers": [dict(peer) for peer in profile.peers]}
    return _response(profile=profile, draft_id=draft_id, error=error,
                     interface_fields=EDITABLE_INTERFACE, peer_fields=EDITABLE_PEER,
                     values=values)


@bp.get("")
@admin_required
def index():
    return _response(profile=None, draft_id="", error="", interface_fields=EDITABLE_INTERFACE,
                     peer_fields=EDITABLE_PEER, values=None)


@bp.post("/preview")
@admin_required
def preview():
    body_limit = MAX_PROFILE_BYTES + 128 * 1024
    current_limit = request.max_content_length
    request.max_content_length = min(current_limit, body_limit) if current_limit is not None else body_limit
    request.max_form_parts = min(request.max_form_parts or 3, 3)
    request.max_form_memory_size = min(request.max_form_memory_size or 64 * 1024, 64 * 1024)
    uploaded = request.files.get("profile")
    if uploaded is None or not uploaded.filename:
        return index_error("Choose a WireGuard .conf file.", 400)
    if not uploaded.filename.lower().endswith(".conf"):
        return index_error("Choose a .conf file.", 400)
    payload = uploaded.stream.read(MAX_PROFILE_BYTES + 1)
    try:
        profile = parse_profile(payload)
        draft_id = _drafts().create(int(g.user["id"]), payload)
    except ProfileError:
        return index_error("The profile is invalid or exceeds the supported limits.", 400)
    except OSError:
        current_app.logger.exception("WireGuard draft could not be stored")
        return index_error("Temporary server storage is unavailable.", 503)
    audit("wireguard_profile_preview", "network_profile", draft_id, outcome="success")
    return _view(profile, draft_id)


@bp.post("/export")
@admin_required
def export_profile():
    draft_id = request.form.get("draft_id", "")
    try:
        original = _drafts().read(draft_id, int(g.user["id"]))
        profile = parse_profile(original)
        if profile.hooks:
            return _view(profile, draft_id, error="Remove command hooks outside this editor before export. They are never executed.",
                         values=_submitted_values(profile))
        values = _submitted_values(profile)
        output = update_profile(profile, values["interface"], values["peers"])
    except ProfileError:
        return index_error("The draft is invalid, expired or belongs to another administrator.", 400)
    except OSError:
        current_app.logger.exception("WireGuard draft could not be read")
        return index_error("Temporary server storage is unavailable.", 503)
    _drafts().delete(draft_id, int(g.user["id"]))
    audit("wireguard_profile_export", "network_profile", draft_id, outcome="success")
    response = send_file(BytesIO(output), mimetype="text/plain", as_attachment=True,
                         download_name="wireguard-profile.conf", max_age=0)
    response.headers["Cache-Control"] = "no-store, private"
    return response


def _submitted_values(profile: ParsedProfile) -> dict:
    interface = {key: request.form.get(f"interface_{key}", profile.interface.get(key, ""))
                 for key in EDITABLE_INTERFACE}
    peers = []
    for index, peer in enumerate(profile.peers):
        peers.append({key: request.form.get(f"peer_{index}_{key}", peer.get(key, ""))
                      for key in EDITABLE_PEER})
    return {"interface": interface, "peers": peers}


def index_error(message: str, status: int):
    return _response(profile=None, draft_id="", error=message,
                     interface_fields=EDITABLE_INTERFACE, peer_fields=EDITABLE_PEER,
                     values=None), status

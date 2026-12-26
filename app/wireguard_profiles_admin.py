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


def _message(en: str, de: str) -> str:
    return en if g.language == "en" else de


def limit_request() -> None:
    """Bound the sensitive request envelope before global CSRF reads form data."""
    if request.method != "POST" or request.endpoint not in {
        "wireguard_profiles_admin.preview", "wireguard_profiles_admin.export_profile",
    }:
        return
    if request.endpoint == "wireguard_profiles_admin.preview":
        cap = MAX_PROFILE_BYTES + 128 * 1024
        expected = "multipart/form-data"
        request.max_form_parts = min(request.max_form_parts or 3, 3)
        request.max_form_memory_size = min(request.max_form_memory_size or 64 * 1024, 64 * 1024)
    else:
        cap = 256 * 1024
        expected = "application/x-www-form-urlencoded"
        request.max_form_memory_size = min(request.max_form_memory_size or cap, cap)
    existing = request.max_content_length
    request.max_content_length = min(existing, cap) if existing is not None else cap
    if request.headers.get("Transfer-Encoding") or (
        request.content_length is not None and request.content_length > request.max_content_length
    ):
        abort(413)
    if request.mimetype != expected:
        abort(415)


@bp.after_request
def _private_response(response):
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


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
    files = request.files.getlist("profile")
    if len(files) != 1 or not files[0].filename or set(request.files) != {"profile"}:
        return index_error(_message("Choose a WireGuard .conf file.", "Wähle eine WireGuard-.conf-Datei."), 400)
    uploaded = files[0]
    if not uploaded.filename.lower().endswith(".conf"):
        return index_error(_message("Choose a .conf file.", "Wähle eine .conf-Datei."), 400)
    try:
        payload = uploaded.stream.read(MAX_PROFILE_BYTES + 1)
        profile = parse_profile(payload)
        draft_id = _drafts().create(int(g.user["id"]), payload)
    except ProfileError:
        return index_error(_message("The profile is invalid or exceeds the supported limits.",
                                    "Das Profil ist ungültig oder überschreitet die zulässigen Grenzen."), 400)
    except OSError as exc:
        current_app.logger.warning("WireGuard draft storage failed (%s)", type(exc).__name__)
        return index_error(_message("Temporary server storage is unavailable.",
                                    "Der temporäre Serverspeicher ist nicht verfügbar."), 503)
    audit("wireguard_profile_preview", "network_profile", draft_id, outcome="success")
    return _view(profile, draft_id)


@bp.post("/export")
@admin_required
def export_profile():
    draft_ids = request.form.getlist("draft_id")
    if len(draft_ids) != 1:
        return index_error(_message("The draft is invalid, expired or belongs to another administrator.",
                                    "Der Entwurf ist ungültig, abgelaufen oder gehört einem anderen Administrator."), 400)
    draft_id = draft_ids[0]
    store = _drafts()
    try:
        original = store.read(draft_id, int(g.user["id"]))
        profile = parse_profile(original)
        if profile.hooks:
            return _view(profile, draft_id, error=_message(
                "Remove command hooks outside this editor before export. They are never executed.",
                "Entferne Befehlshooks außerhalb dieses Editors vor dem Export. Sie werden nie ausgeführt."))
        try:
            values = _submitted_values(profile)
            output = update_profile(profile, values["interface"], values["peers"])
        except ProfileError:
            return _view(profile, draft_id, error=_message(
                "The edited profile contains invalid values. Review the original fields and try again.",
                "Das bearbeitete Profil enthält ungültige Werte. Prüfe die ursprünglichen Felder und versuche es erneut.")), 400
        store.delete(draft_id, int(g.user["id"]))
    except ProfileError:
        return index_error(_message("The draft is invalid, expired or belongs to another administrator.",
                                    "Der Entwurf ist ungültig, abgelaufen oder gehört einem anderen Administrator."), 400)
    except OSError as exc:
        current_app.logger.warning("WireGuard draft storage failed (%s)", type(exc).__name__)
        return index_error(_message("Temporary server storage is unavailable.",
                                    "Der temporäre Serverspeicher ist nicht verfügbar."), 503)
    audit("wireguard_profile_export", "network_profile", draft_id, outcome="success")
    response = send_file(BytesIO(output), mimetype="text/plain", as_attachment=True,
                         download_name="wireguard-profile.conf", max_age=0)
    return response


def _submitted_values(profile: ParsedProfile) -> dict:
    allowed = {"_csrf_token", "draft_id", *(f"interface_{key}" for key in EDITABLE_INTERFACE)}
    allowed.update(f"peer_{index}_{key}" for index in range(len(profile.peers)) for key in EDITABLE_PEER)
    if set(request.form) - allowed or any(len(request.form.getlist(key)) != 1 for key in request.form):
        raise ProfileError("Invalid edited profile envelope")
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

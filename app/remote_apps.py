"""Read-only local capabilities and a signed-in user's RemoteApp grants."""
from __future__ import annotations

from datetime import datetime, timezone

from flask import Blueprint, abort, current_app, g, jsonify, render_template, request, url_for

from .access_control import has_feature, is_admin
from .auth import login_required
from .local_system_status import is_local_agent_selection, local_capability_catalog
from .companion_agent import status
from .federation_remote_clock_client import authorized_clock_peer, fetch_peer_clock
from .federation_store import FederationStore, sanitize_peer_id
from .remote_app_catalog import RemoteAppCatalog
from .linux_remote_presets import linux_preset_host

bp = Blueprint("remote_apps", __name__, url_prefix="/remote/apps")


def _availability(root: str) -> str:
    try:
        agent = status(root, check_process=False)
    except OSError as exc:
        current_app.logger.warning("Remote app catalog status unavailable (%s)", type(exc).__name__)
        return "unknown"

    if agent["platform"] != "windows":
        return "unsupported"
    if not agent["installed"]:
        return "missing"
    if not agent["running"]:
        return "offline"
    if agent["stop_pending"]:
        return "stopping"
    return "active"


@bp.after_request
def _private_catalog(response):
    response.cache_control.private = True
    response.cache_control.no_store = True
    return response


def _local_catalog(root: str) -> dict:
    return local_capability_catalog(
        root, documents_allowed=has_feature(g.user, "documents"),
        document_browser_url=url_for("documents.index"), smart_allowed=is_admin(),
    )


@bp.get("/capabilities")
@login_required
def capabilities():
    # Never silently substitute the local instance for an explicitly requested peer.
    if not is_local_agent_selection(request.args.getlist("agent")):
        abort(404)
    return jsonify(source="local", version=1, capabilities=_local_catalog(current_app.config["DOCUMENT_ROOT"]))


def _render_catalog(root: str, *, peer_clock=None, peer_error=None, peer_selected=""):
    peer_clocks = []
    if is_admin():
        for listed in FederationStore(root).list_peers():
            try:
                peer = authorized_clock_peer(root, listed["peer_id"])
            except (PermissionError, ValueError):
                continue
            peer_clocks.append({"id": peer["peer_id"], "label": peer["label"]})
    grants = RemoteAppCatalog(root).visible_for(g.user["id"])
    apps = []
    for row in grants:
        label = row.get("label")
        if not isinstance(label, str) or not label.strip():
            continue
        description = row.get("description")
        apps.append({
            "label": label,
            "description": description if isinstance(description, str) else "",
            "favorite": row.get("favorite") is True,
        })
    local = _local_catalog(root)
    smart_checked_at = None
    if local["smart"]["status"] == "available":
        smart_checked_at = datetime.fromtimestamp(
            local["smart"]["value"]["checked_at"], timezone.utc,
        ).isoformat(timespec="seconds")
    return render_template(
        "remote/apps.html", apps=apps, availability=_availability(root), local=local,
        peer_clocks=peer_clocks, peer_clock=peer_clock, peer_error=peer_error, peer_selected=peer_selected,
        show_linux_profiles=is_admin() and linux_preset_host(), smart_checked_at=smart_checked_at,
    )


@bp.get("")
@login_required
def index():
    # Keep the HTML and typed capability source selection identical.
    if not is_local_agent_selection(request.args.getlist("agent")):
        abort(404)
    return _render_catalog(current_app.config["DOCUMENT_ROOT"])


@bp.post("/peer-clock")
@login_required
def peer_clock():
    if not is_admin():
        abort(403)
    peer_ids = request.form.getlist("peer")
    if set(request.form) != {"peer", "_csrf_token"} or len(request.form.getlist("_csrf_token")) != 1:
        abort(400)
    if len(peer_ids) != 1 or not peer_ids[0] or len(peer_ids[0]) > 120:
        abort(400)
    root = current_app.config["DOCUMENT_ROOT"]
    selected = peer_ids[0]
    try:
        canonical = sanitize_peer_id(selected)
    except ValueError:
        abort(400)
    if canonical != selected:
        abort(400)
    try:
        value = fetch_peer_clock(root, selected)
    except PermissionError:
        return _render_catalog(root, peer_error="denied", peer_selected=selected), 403
    except (ConnectionError, ValueError, TimeoutError):
        return _render_catalog(root, peer_error="unavailable", peer_selected=selected), 502
    return _render_catalog(root, peer_clock=value, peer_selected=selected)

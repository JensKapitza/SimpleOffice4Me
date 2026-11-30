"""Private same-origin endpoints, mounted on the existing Kids game blueprint."""
import ipaddress
from urllib.parse import urlsplit

from flask import current_app, g, jsonify, make_response, render_template, request, session, url_for

from .access_control import has_feature, is_admin
from .auth import login_required
from .desktop_proxy_status import _lan_proxy_status
from .federation_qr_image import render_qr_svg
from .kids_reaction_pico_profiles import PAGE_ACTIONS, STATION_ID, load_profile, save_profile, validate_profile
from .kids_reaction_pico_workflow_service import PicoWorkflows, rule_reference
from .v3_capabilities import enabled
from .kids_reaction_room import CODE, MAX_TICKETS, TOKEN, ReactionRooms, RoomError, digest


PRIVATE_NETWORKS = tuple(map(ipaddress.ip_network, (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
)))
ACTION_FIELDS = {
    "host": frozenset(), "join": {"code"}, "state": frozenset(),
    "start": {"mode"}, "next": frozenset(), "stop": frozenset(), "leave": frozenset(),
    "ack": {"ticket"}, "press": {"ticket", "ms"},
}


def _local_address(value: str | None) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return address.is_loopback or any(address in network for network in PRIVATE_NETWORKS)


def _local_origin(raw: str) -> bool:
    try:
        origin = urlsplit(raw)
        port = origin.port
    except ValueError:
        return False
    return (
        origin.scheme == "https" and (port is None or 0 < port <= 65535)
        and not (origin.username or origin.password or origin.query or origin.fragment)
        and origin.path in {"", "/"}
        and (origin.hostname == "localhost" or _local_address(origin.hostname))
    )


def _room_network() -> bool:
    # The app's LAN proxy middleware already authenticates and consumes proxy
    # headers before rewriting these WSGI values. Never consume raw headers
    # here or accept a public hostname merely because its backend is loopback.
    return (
        request.is_secure and _local_origin(request.host_url) and _local_address(request.remote_addr)
        and not any(name.lower().startswith(("x-forwarded-", "x-real-ip", "forwarded"))
                    for name in request.headers.keys())
    )


def _response(value, status=200, *, local_serial=False):
    response = make_response(value, status)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    serial = "(self)" if local_serial else "()"
    response.headers["Permissions-Policy"] = (
        f"camera=(), microphone=(), geolocation=(), display-capture=(), serial={serial}"
    )
    return response


@login_required
def room_page():
    allowed = _room_network()
    lan_url = ""
    if _local_address(request.remote_addr):
        proxy = _lan_proxy_status(current_app.config["DOCUMENT_ROOT"])
        origin = proxy.get("origin", "")
        if proxy.get("state") == "running" and _local_origin(origin):
            lan_url = origin.rstrip("/") + url_for("kids_reaction.rooms")
    task_choices = {}
    root = current_app.config["DOCUMENT_ROOT"]
    workflow_setup = allowed and _pico_workflows_allowed(root)
    if workflow_setup:
        task_choices = PicoWorkflows(root).choices(str(g.user["username"]))
    return _response(render_template(
        "kids/reaction_rooms.html", kids_mode=True, rooms_allowed=allowed, room_lan_url=lan_url,
        pico_page_actions=PAGE_ACTIONS if allowed else {}, pico_task_choices=task_choices, pico_task_setup=workflow_setup,
    ), local_serial=allowed)


def _action():
    if request.mimetype != "application/json" or not 2 <= (request.content_length or 0) <= 256:
        raise RoomError("bad_request", 400)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise RoomError("bad_request", 400)
    action = data.get("action")
    if not isinstance(action, str) or action not in ACTION_FIELDS or set(data) != ACTION_FIELDS[action] | {"action"}:
        raise RoomError("bad_request", 400)
    if action == "join":
        code = data["code"]
        if not isinstance(code, str) or len(code) > 16 or not CODE.fullmatch(code.strip().upper()):
            raise RoomError("bad_request", 400)
        data["code"] = code.strip().upper()
    elif action == "start" and data["mode"] not in ("duel", "practice", "ordered"):
        raise RoomError("bad_request", 400)
    if action in {"ack", "press"} and (type(data["ticket"]) is not int or not 1 <= data["ticket"] <= MAX_TICKETS):
        raise RoomError("bad_request", 400)
    if action == "press" and (type(data["ms"]) is not int or not 0 <= data["ms"] <= 120_000):
        raise RoomError("bad_request", 400)
    return action, data


@login_required
def room_qr():
    # QR encodes the same short code the host reads aloud — no new secret.
    # The payload URL is display-only for the host's own browser.
    if not _room_network():
        return _response(jsonify(error="local_https_only"), 403)
    code = (request.args.get("code", "") or "").strip().upper()
    if len(code) > 16 or not CODE.fullmatch(code):
        return _response(jsonify(error="bad_request"), 400)
    join_url = request.host_url.rstrip("/") + url_for("kids_reaction.rooms") + "?code=" + code
    response = make_response(render_qr_svg(join_url), 200)
    response.headers["Content-Type"] = "image/svg+xml; charset=utf-8"
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@login_required
def room_api():
    # Browser mutations also pass the normal app CSRF gate. Do not accept
    # foreign Origin even when the calling browser might have a valid token.
    if not _room_network() or request.headers.get("Origin", request.host_url.rstrip("/")) != request.host_url.rstrip("/"):
        return _response(jsonify(error="local_https_only"), 403)
    session_key = session.get("_csrf_token")
    if not isinstance(session_key, str) or not session_key or not session_key.isascii():
        return _response(jsonify(error="session_required"), 403)
    actor = g.user["id"]
    browser = digest(session_key)
    rooms = current_app.extensions.get("kids_reaction_rooms")
    if rooms is None:
        rooms = current_app.extensions.setdefault("kids_reaction_rooms", ReactionRooms())
    try:
        action, data = _action()
        if action in {"host", "join"}:
            return _response(jsonify(rooms.enter(actor, browser, data.get("code"))), 201)
        token = request.headers.get("X-Reaction-Station", "")
        if not TOKEN.fullmatch(token):
            raise RoomError("room_gone", 410)
        return _response(jsonify(rooms.act(actor, browser, token, action, data)))
    except RoomError as exc:
        return _response(jsonify(error=exc.code), exc.status)


@login_required
def room_pico_profile(identity):
    if not _room_network() or request.headers.get("Origin", request.host_url.rstrip("/")) != request.host_url.rstrip("/"):
        return _response(jsonify(error="local_https_only"), 403)
    if not STATION_ID.fullmatch(identity):
        return _response(jsonify(error="bad_request"), 400)
    raw = None
    if request.method == "POST":
        # The application's existing CSRF gate also applies here.
        if request.mimetype != "application/json" or not 2 <= (request.content_length or 0) <= 2048:
            return _response(jsonify(error="bad_request"), 400)
        try:
            raw = validate_profile(request.get_json(silent=True))
        except ValueError:
            return _response(jsonify(error="bad_request"), 400)
    root, owner = current_app.config["DOCUMENT_ROOT"], g.user["id"]
    try:
        if raw is not None and any(rule_reference(action) for action in raw["bindings"].values()):
            if not _pico_workflows_allowed(root):
                return _response(jsonify(error="workflow_not_permitted"), 403)
            PicoWorkflows(root).verify_bindings(str(g.user["username"]), raw)
        profile = load_profile(root, owner, identity) if raw is None else save_profile(root, owner, identity, raw)
    except (OSError, ValueError):
        return _response(jsonify(error="profile_unavailable"), 409)
    if raw is not None and _pico_workflows_allowed(root):
        PicoWorkflows(root).revoke(str(g.user["username"]), identity)
    return _response(jsonify(profile))


def _pico_workflows_allowed(root):
    # Pilot remains adult/admin-controlled with the same project permission as tasks.
    return is_admin() and has_feature(g.user, "projects") and enabled("v3.automation", root=root)


@login_required
def room_pico_workflow(identity):
    origin = request.host_url.rstrip("/")
    if not _room_network() or request.headers.get("Origin") != origin:
        return _response(jsonify(error="local_https_only"), 403)
    if not STATION_ID.fullmatch(identity):
        return _response(jsonify(error="bad_request"), 400)
    root = current_app.config["DOCUMENT_ROOT"]
    browser_key = session.get("_csrf_token")
    if not _pico_workflows_allowed(root) or not isinstance(browser_key, str) or not browser_key or not browser_key.isascii():
        return _response(jsonify(error="workflow_not_permitted"), 403)
    if request.mimetype != "application/json" or not 2 <= (request.content_length or 0) <= 192:
        return _response(jsonify(error="bad_request"), 400)
    raw = request.get_json(silent=True)
    action = raw.get("action") if isinstance(raw, dict) else None
    keys = {"arm": {"action"}, "press": {"action", "button", "token"}, "revoke": {"action", "token"}}
    if not isinstance(action, str) or action not in keys or set(raw) != keys[action]:
        return _response(jsonify(error="bad_request"), 400)
    if action == "press" and (not isinstance(raw["button"], str) or raw["button"] not in tuple("1234567")):
        return _response(jsonify(error="bad_request"), 400)
    actor, browser = str(g.user["username"]), digest(browser_key)

    def read_profile():
        return load_profile(root, g.user["id"], identity)

    try:
        workflows = PicoWorkflows(root)
        if action == "arm":
            return _response(jsonify(workflows.arm(actor, browser, identity, read_profile())), 201)
        if action == "revoke":
            workflows.revoke(actor, identity, browser=browser, token=raw["token"])
            return _response(jsonify(status="revoked"))
        status = workflows.press(actor, browser, identity, read_profile, raw["button"], raw["token"])
    except (ValueError, OSError):
        return _response(jsonify(error="workflow_unavailable"), 409)
    return _response(jsonify(status=status), 200 if status == "succeeded" else 409)

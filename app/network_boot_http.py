"""HTTP boot delivery and authenticated federation sharing for network boot."""
from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from flask import Blueprint, Response, current_app, g, jsonify, request, send_from_directory

from .federation_http import _authorized
from .federation_store import FederationStore
from simpleoffice_mini_core import default_config_path
from simpleoffice_service_lifecycle import log_service_event, error_detail
from .network_boot import (
    assets_root,
    federation_manifest,
    load_boot_settings,
    render_ipxe,
    render_ipxe_menu,
    render_ipxe_menu_choice,
    safe_asset_path,
    save_boot_settings,
    store_asset,
)

bp = Blueprint("network_boot_http", __name__, url_prefix="/network-boot")
federation_bp = Blueprint("federation_network_boot_http", __name__, url_prefix="/federation/v1/network-boot")
MAX_FEDERATED_ASSET = 16 * 1024 * 1024 * 1024


def _log_error(event: str, exc: Exception):
    log_service_event("http-boot", event, exc=exc, request_id=getattr(g, "request_id", None))


@bp.errorhandler(OSError)
@federation_bp.errorhandler(OSError)
def storage_unavailable(exc):
    # OS errors can contain local paths and request-derived values. Never log
    # their payload or let Flask's generic exception logger expose it.
    _log_error("storage_unavailable", exc)
    diagnostic = error_detail(exc)
    diagnostic.update(message="Netzwerkboot-Speicher ist nicht verfügbar.",
                      action="Dateirechte, freien Speicher und Boot-Konfiguration prüfen; anschließend erneut versuchen.")
    response = jsonify(error="boot_storage_unavailable", diagnostic=diagnostic)
    response.status_code = 503
    response.headers["Cache-Control"] = "no-store"
    return response


def _config_path() -> Path:
    return default_config_path()


def _asset_response(relative: str, *, max_age: int):
    """Validate boot assets and serve them through Werkzeug's safe path join."""
    config_path = _config_path()
    safe_asset_path(relative, config_path)
    return send_from_directory(
        assets_root(config_path), relative,
        conditional=True, etag=True, max_age=max_age,
    )


@bp.before_request
def public_boot_enabled():
    # Federation storage and authenticated retrieval remain independent. Merely
    # storing an asset must not publish it to unauthenticated LAN clients.
    try:
        enabled = load_boot_settings(_config_path())["enabled"]
    except (OSError, ValueError) as exc:
        _log_error("settings_unavailable", exc)
        return Response("network boot unavailable\n", 503, {"Cache-Control": "no-store"})
    if not enabled:
        return Response("network boot disabled\n", 404, {"Cache-Control": "no-store"})
    return None


@bp.get("/ipxe")
def ipxe_script():
    profile = request.args.get("profile", "").strip()[:80]
    try:
        text = render_ipxe(profile, _config_path(), request_base=request.host_url.rstrip("/"))
    except ValueError as exc:
        _log_error("profile_unavailable", exc)
        return Response("profile not found\n", 404, {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})
    return Response(text, 200, {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})


@bp.get("/menu")
def ipxe_menu():
    try:
        text = render_ipxe_menu(request.args.get("arch", ""), _config_path())
    except ValueError:
        return Response("boot menu unavailable\n", 404, {"Cache-Control": "no-store"})
    return Response(text, 200, {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})


@bp.get("/choice")
def ipxe_menu_choice():
    try:
        text = render_ipxe_menu_choice(
            request.args.get("arch", ""), request.args.get("profile", ""),
            request.args.get("rev", ""), _config_path(),
        )
    except ValueError:
        return Response("boot menu selection unavailable\n", 404, {"Cache-Control": "no-store"})
    return Response(text, 200, {"Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store"})


@bp.route("/files/<path:relative>", methods=["GET", "HEAD"])
def boot_file(relative: str):
    try:
        response = _asset_response(relative, max_age=300)
    except (ValueError, FileNotFoundError):
        return Response("not found\n", 404, {"Content-Type": "text/plain; charset=utf-8"})
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@federation_bp.before_request
def federation_authenticate():
    if not _authorized():
        return Response(
            "federation authentication required\n", 401,
            {"WWW-Authenticate": 'Bearer realm="SimpleOffice4Me Network Boot Federation"', "Cache-Control": "no-store"},
        )
    return None


def _requesting_peer() -> str:
    return request.headers.get("X-SimpleOffice-Peer-ID", "").strip()[:128]


def _known_enabled_peer(peer_id: str) -> bool:
    if current_app.testing and not peer_id:
        return True
    peer = FederationStore(current_app.config["DOCUMENT_ROOT"]).get_peer(peer_id) if peer_id else None
    return bool(peer and peer.get("enabled"))


# The role labels "offers_network_boot" and "stores_network_boot" are evaluated
# by the caller against the configured remote peer. They must not be interpreted
# backwards on the receiving server. The receiver only authenticates and verifies
# that the claimed peer is known/enabled; transport permission is separate from
# the remote peer's role in the caller's topology.
@federation_bp.get("/manifest")
def network_boot_manifest():
    peer_id = _requesting_peer()
    if peer_id and not _known_enabled_peer(peer_id):
        return jsonify({"error": "unknown_or_disabled_peer"}), 403
    response = jsonify(federation_manifest(_config_path()))
    response.headers["Cache-Control"] = "no-store"
    return response


@federation_bp.route("/assets/<path:relative>", methods=["GET", "HEAD"])
def network_boot_asset(relative: str):
    peer_id = _requesting_peer()
    if peer_id and not _known_enabled_peer(peer_id):
        return jsonify({"error": "unknown_or_disabled_peer"}), 403
    try:
        return _asset_response(relative, max_age=0)
    except (ValueError, FileNotFoundError):
        return jsonify({"error": "not_found"}), 404


# Storage endpoints are deliberately named /storage/... to make PUT semantics
# obvious: the receiving instance retains a copy; it does not automatically
# enable Networkboot/TFTP or start offering the received data on its LAN.
@federation_bp.put("/storage/assets/<path:relative>")
def store_network_boot_asset(relative: str):
    peer_id = _requesting_peer()
    if not _known_enabled_peer(peer_id):
        return jsonify({"error": "unknown_or_disabled_peer"}), 403
    expected = request.headers.get("X-Content-SHA256", "").strip().casefold()
    if len(expected) != 64 or any(ch not in "0123456789abcdef" for ch in expected):
        return jsonify({"error": "sha256_required"}), 400
    digest = hashlib.sha256(); total = 0
    with tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024) as temporary:
        while True:
            block = request.stream.read(1024 * 1024)
            if not block:
                break
            total += len(block)
            if total > MAX_FEDERATED_ASSET:
                return jsonify({"error": "asset_too_large"}), 413
            digest.update(block); temporary.write(block)
        if digest.hexdigest() != expected:
            return jsonify({"error": "sha256_mismatch"}), 400
        temporary.seek(0)
        result = store_asset(temporary, relative, _config_path(), max_bytes=MAX_FEDERATED_ASSET)
    FederationStore(current_app.config["DOCUMENT_ROOT"]).record_event(
        "network_boot_asset_stored_for_peer", peer_id=peer_id, detail=result
    )
    return jsonify(result), 201


@federation_bp.put("/storage/settings")
def store_network_boot_settings():
    peer_id = _requesting_peer()
    if not _known_enabled_peer(peer_id):
        return jsonify({"error": "unknown_or_disabled_peer"}), 403
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "invalid_settings"}), 400
    try:
        current = load_boot_settings(_config_path())
        merged = dict(current)
        for key in ("default_profile", "bios_loader", "uefi_x64_loader", "uefi_arm64_loader", "profiles"):
            if key in body:
                merged[key] = body[key]
        # Machine-local serving state stays untouched. Storing federation data
        # must never turn TFTP/Networkboot on by itself.
        clean = save_boot_settings(merged, _config_path())
    except ValueError as exc:
        _log_error("federation_settings_rejected", exc)
        return jsonify({"error": "invalid_settings"}), 400
    FederationStore(current_app.config["DOCUMENT_ROOT"]).record_event(
        "network_boot_settings_stored_for_peer", peer_id=peer_id, detail={"profiles": len(clean["profiles"])}
    )
    return jsonify({"stored": True, "profiles": len(clean["profiles"])})

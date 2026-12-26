"""Admin controls for live audio streaming."""
from __future__ import annotations
import sqlite3
import threading
import platform

import time

from flask import Blueprint, abort, current_app, g, jsonify, render_template, request

from .access_control import audit, is_admin
from .audio_output_discovery import (WindowsFFmpegUnavailable, WindowsFFplayUnavailable,
                                     discover_receiver_outputs, discover_microphone_inputs)
from .audio_streamer import WindowsReceiverOutputRequired, manager, receiver_sdp
from .optional_local_setup import bundled_android_runtime
from .auth import login_required
from .audio_streamer_config import settings as stream_settings, DEFAULTS, default_settings
from .translations import translate as _translate

bp = Blueprint("audio_streamer_admin", __name__, url_prefix="/admin/mini-services/audio/streamer")
_target_scan_lock = threading.Lock()


def _tr(key: str) -> str:
    return _translate(getattr(g, "language", "de"), key)


def admin_required(view):
    @login_required
    def wrapped_view(**kwargs):
        if not is_admin(g.user):
            abort(403)
        return view(**kwargs)
    wrapped_view.__name__ = view.__name__
    return wrapped_view


def payload() -> dict:
    value = request.get_json(silent=True)
    if not isinstance(value, dict):
        raise ValueError(_tr("audio_streamer.error.json_object"))
    return value


def _configuration_error(error=None):
    if isinstance(error, WindowsReceiverOutputRequired):
        return jsonify(error=_tr("audio_streamer.error.windows_output"), code="windows_receiver_output_required"), 400
    return jsonify({"error": _tr("audio_streamer.error.configuration")}), 400


def _runtime_error(error=None):
    if isinstance(error, WindowsFFplayUnavailable):
        return jsonify(error=_tr("audio_streamer.error.windows_ffplay"), code="windows_ffplay_missing"), 503
    if isinstance(error, WindowsFFmpegUnavailable):
        return jsonify(error=_tr("audio_streamer.error.windows_ffmpeg"), code="windows_ffmpeg_missing"), 503
    return jsonify({"error": _tr("audio_streamer.error.unavailable")}), 503


@bp.get("")
@admin_required
def page():
    from .streamer_care_hints import suggest_streamer_review
    state = manager.status()
    android = bundled_android_runtime()
    return render_template("admin/audio_streamer.html", status=state,
                           settings={name: stream_settings(name) for name in DEFAULTS},
                           windows_audio=platform.system() == "Windows", android_audio=android,
                           streamer_hints=[] if android else suggest_streamer_review(state))


@bp.get("/status")
@admin_required
def status():
    return jsonify(manager.status())


@bp.get("/outputs")
@admin_required
def outputs():
    try:
        result = discover_receiver_outputs(current_app.config.get("DOCUMENT_ROOT"))
    except (RuntimeError, OSError) as exc:
        audit(
            "audio_output_discovery_failed",
            "audio_stream",
            "outputs",
            outcome="failure",
            detail={"error_type": type(exc).__name__},
        )
        return _runtime_error(exc)
    audit("audio_output_discovery", "audio_stream", "outputs", detail={"count": len(result)})
    response = {"outputs": result, "count": len(result), "state": "completed", "updated_at": time.time()}
    if platform.system() == "Windows":
        response["message"] = _tr("audio_streamer.outputs.windows_default")
    return jsonify(response)


@bp.get("/inputs")
@admin_required
def inputs():
    try:
        result = discover_microphone_inputs(request.args.get("backend", "auto"),
                                            document_root=current_app.config.get("DOCUMENT_ROOT"))
    except ValueError:
        return jsonify(error=_tr("audio_streamer.error.backend")), 400
    except (RuntimeError, OSError) as exc:
        audit("audio_input_discovery_failed", "audio_stream", "inputs", outcome="failure", detail={"error_type": type(exc).__name__})
        if isinstance(exc, WindowsFFmpegUnavailable):
            return _runtime_error(exc)
        return jsonify(error=_tr("audio_streamer.error.no_inputs"), code="input_discovery_failed"), 503
    return jsonify({"inputs": result, "count": len(result), "state": "completed", "updated_at": time.time()})


@bp.post("/sender/start")
@admin_required
def sender_start():
    try:
        data = payload()
        result = manager.configured_start("sender", data)
    except (ValueError, TypeError):
        return _configuration_error()
    except (RuntimeError, OSError) as exc:
        audit(
            "audio_stream_sender_failed",
            "audio_stream",
            "sender",
            outcome="failure",
            detail={"error_type": type(exc).__name__},
        )
        return _runtime_error(exc)
    audit("audio_stream_sender_started", "audio_stream", "sender")
    return jsonify(result), 202


@bp.post("/sender/stop")
@admin_required
def sender_stop():
    manager.stop_sender()
    audit("audio_stream_sender_stopped", "audio_stream", "sender")
    return jsonify({"stopped": True})


@bp.post("/receiver/start")
@admin_required
def receiver_start():
    try:
        data = payload()
        result = manager.configured_start("receiver", data)
    except (ValueError, TypeError) as exc:
        return _configuration_error(exc)
    except (RuntimeError, OSError) as exc:
        audit(
            "audio_stream_receiver_failed",
            "audio_stream",
            "receiver",
            outcome="failure",
            detail={"error_type": type(exc).__name__},
        )
        return _runtime_error(exc)
    audit("audio_stream_receiver_started", "audio_stream", "receiver")
    return jsonify(result), 202


@bp.post("/receiver/stop")
@admin_required
def receiver_stop():
    manager.stop_receiver()
    audit("audio_stream_receiver_stopped", "audio_stream", "receiver")
    return jsonify({"stopped": True})


@bp.post("/targets/scan")
@admin_required
def targets_scan():
    from .audio_target_discovery import targets_from_profiles
    from .federation_discovery_lan import discover_lan
    if not _target_scan_lock.acquire(blocking=False):
        return jsonify(error=_tr("audio_streamer.error.scan_running")), 409
    try:
        result = discover_lan(current_app.config["DOCUMENT_ROOT"])
        targets = targets_from_profiles(result["peers"])
        response = jsonify(state="completed", targets=targets, count=len(targets),
                           updated_at=time.time(), networks=result["networks"],
                           scope=_tr("audio_streamer.targets.scope"))
        response.headers["Cache-Control"] = "no-store"
        return response
    except (OSError, ValueError, sqlite3.Error) as exc:
        audit("audio_target_scan_failed", "audio_stream", "sender", outcome="failure", detail={"error_type": type(exc).__name__})
        return jsonify(state="failed", updated_at=time.time(), error=_tr("audio_streamer.error.scan_failed")), 503
    finally:
        _target_scan_lock.release()


@bp.get("/settings")
@admin_required
def settings_get():
    return jsonify({name: stream_settings(name) for name in DEFAULTS})


@bp.post("/<service>/settings")
@admin_required
def settings_save(service):
    if service not in DEFAULTS:
        abort(404)
    try:
        data = payload()
        value = stream_settings(service, {**stream_settings(service), **data})
        if not value["enabled"]:
            getattr(manager, "stop_" + service)()
    except (ValueError, TypeError):
        return _configuration_error()
    audit("audio_stream_settings", "audio_stream", service, detail={"enabled": value["enabled"], "autostart": value["autostart"]})
    return jsonify(value)


@bp.post("/<service>/reset")
@admin_required
def settings_reset(service):
    if service not in DEFAULTS:
        abort(404)
    getattr(manager, "stop_" + service)()
    return jsonify(stream_settings(service, default_settings(service)))


@bp.post("/<service>/restart")
@admin_required
def restart(service):
    if service not in DEFAULTS:
        abort(404)
    try:
        result = manager.configured_start(service, restart=True)
    except (ValueError, TypeError) as exc:
        return _configuration_error(exc)
    except (OSError, RuntimeError) as exc:
        return _runtime_error(exc)
    audit("audio_stream_restarted", "audio_stream", service)
    return jsonify(result), 202


@bp.get("/receiver.sdp")
@admin_required
def receiver_sdp_download():
    try:
        content = receiver_sdp(int(request.args.get("port") or 5004))
    except (ValueError, TypeError):
        return jsonify({"error": _tr("audio_streamer.error.rtp_port")}), 400
    return content, 200, {"Content-Type": "application/sdp"}


@bp.errorhandler(sqlite3.Error)
def storage_error(exc):
    audit("audio_storage_failed", "service", "audio-streamer", outcome="failure", detail={"error_type": type(exc).__name__})
    return jsonify(error=_tr("audio_streamer.error.storage")), 503

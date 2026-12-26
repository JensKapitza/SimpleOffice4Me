"""Administrator UI for the optional SimpleOffice Remote companion features."""
from __future__ import annotations

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, url_for

from .access_control import audit, is_admin
from .auth import login_required
from . import companion_agent
from .companion_agent import CompanionLifecycleBusy, CompanionProcessProbeError, install, start, status, stop
from .db import get_db
from .linux_remote_presets import LINUX_REMOTE_PRESETS, LinuxRemotePresets, LinuxRemotePresetStateError, linux_preset_host as _linux_preset_host
from .remote_app_catalog import RemoteAppCatalog
from simpleoffice_linux_worker_readiness import configured_worker_diagnosis
from .translations import translate

bp = Blueprint("remote_admin", __name__, url_prefix="/admin/remote")


def admin_required(view):
    @login_required
    def wrapped_view(**kwargs):
        if not is_admin(g.user):
            abort(403)
        try:
            return view(**kwargs)
        except CompanionProcessProbeError:
            abort(503)
    wrapped_view.__name__ = view.__name__
    return wrapped_view


def _root():
    return current_app.config["DOCUMENT_ROOT"]


def _catalog() -> RemoteAppCatalog:
    return RemoteAppCatalog(_root())


def _redirect():
    return redirect(url_for("remote_admin.index"))


@bp.get("")
@admin_required
def index():
    users = [dict(row) for row in get_db().execute(
        "SELECT id,username,display_name FROM user WHERE is_disabled=0 ORDER BY username COLLATE NOCASE"
    ).fetchall()]
    linux_host = _linux_preset_host()
    linux_presets, preset_error = set(), False
    if linux_host:
        try:
            linux_presets = LinuxRemotePresets(_root()).enabled()
        except LinuxRemotePresetStateError:
            preset_error = True
    worker_state, worker_profiles = (
        configured_worker_diagnosis(linux_presets) if linux_presets else ("", {})
    )
    return render_template(
        "admin/remote.html", agent=status(_root()), apps=_catalog().all(), users=users,
        linux_profiles=LINUX_REMOTE_PRESETS.values() if linux_host else (),
        linux_enabled=linux_presets, linux_preset_error=preset_error,
        linux_worker_state=worker_state, linux_worker_readiness=worker_profiles,
    )


@bp.post("/linux-profiles/<profile_id>")
@admin_required
def configure_linux_profile(profile_id: str):
    if not _linux_preset_host():
        abort(404)
    if (profile_id not in LINUX_REMOTE_PRESETS or set(request.form) != {"_csrf_token", "action"}
            or any(len(request.form.getlist(key)) != 1 for key in request.form)
            or request.form["action"] not in {"enable", "disable"}):
        abort(400)
    enable = request.form["action"] == "enable"
    try:
        changed = LinuxRemotePresets(_root()).change(profile_id, enabled=enable)
    except LinuxRemotePresetStateError:
        abort(409)
    except OSError:
        abort(503)
    if changed:
        audit("linux_remote_profile_enabled" if enable else "linux_remote_profile_disabled",
              "linux_remote_profile", profile_id)
    return redirect(url_for("remote_admin.index", _anchor="linux-profiles"), code=303)


@bp.post("/agent/install")
@admin_required
def install_agent():
    if companion_agent.platform_name() == "android":
        abort(409)
    try:
        result = install(_root())
    except CompanionLifecycleBusy:
        abort(409)
    audit("remote_agent_installed", "service", "companion-agent", detail={"platform": result["platform"]})
    flash(translate(g.language, "remote.agent.prepared"))
    return _redirect()


@bp.post("/agent/start")
@admin_required
def start_agent():
    # The desktop process launcher is not the Android in-app service.
    if companion_agent.platform_name() == "android":
        abort(409)
    try:
        result = start(_root())
    except CompanionLifecycleBusy:
        abort(409)
    except Exception as exc:
        audit("remote_agent_started", "service", "companion-agent", outcome="failure", detail={"error_type": type(exc).__name__})
        if isinstance(exc, CompanionProcessProbeError):
            raise
        flash(translate(g.language, "remote.agent.start.failed").format(exc=exc))
    else:
        audit("remote_agent_started", "service", "companion-agent", detail={"platform": result["platform"]})
        flash(translate(g.language, "remote.agent.started"))
    return _redirect()


@bp.post("/agent/stop")
@admin_required
def stop_agent():
    try:
        result = stop(_root())
    except CompanionLifecycleBusy:
        abort(409)
    audit("remote_agent_stopped", "service", "companion-agent", detail={"platform": result["platform"]})
    flash(translate(g.language, "remote.agent.stopped"))
    return _redirect()


@bp.post("/apps")
@admin_required
def publish_app():
    if companion_agent.platform_name() != "windows":
        abort(409)
    try:
        active_ids = {
            str(row["id"]) for row in get_db().execute(
                "SELECT id FROM user WHERE is_disabled=0"
            ).fetchall()
        }
        allowed_user_ids = [
            user_id for user_id in request.form.getlist("allowed_user_ids")
            if user_id in active_ids
        ]
        row = _catalog().publish(
            label=request.form.get("label", ""),
            executable=request.form.get("executable", ""),
            description=request.form.get("description", ""),
            allowed_user_ids=allowed_user_ids,
            favorite=request.form.get("favorite") == "1",
        )
    except Exception as exc:
        flash(translate(g.language, "remote.app.publish.failed").format(exc=exc))
    else:
        audit("remote_app_published", "remote_app", row["app_id"], detail={"label": row["label"]})
        flash(translate(g.language, "remote.app.published").format(label=row['label']))
    return _redirect()


@bp.post("/apps/<app_id>/remove")
@admin_required
def remove_app(app_id: str):
    try:
        row = _catalog().remove(app_id)
    except Exception as exc:
        flash(translate(g.language, "remote.app.remove.failed").format(exc=exc))
    else:
        audit("remote_app_removed", "remote_app", row["app_id"], detail={"label": row["label"]})
        flash(translate(g.language, "remote.app.removed").format(label=row['label']))
    return _redirect()

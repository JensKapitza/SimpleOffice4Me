"""Owner-only recurring-request draft forms; no rule activation or execution."""
import hashlib
import hmac
import json
import re

from flask import abort, current_app, flash, g, make_response, redirect, render_template, request, session, url_for

from .agent_profile_drafts import list_drafts
from .agent_schedule_drafts import (ExpiredSchedule, change_schedule, create_schedule, get_schedule,
                                    list_schedules, make_values, repeat_source, update_schedule)
from .auth import login_required
from .db import get_db
from .private_agent_transcripts import require_current_owner


_FIELDS = ("profile_id", "title", "prompt", "recurrence", "every_minutes", "local_time", "timezone", "weekday", "run_at")
_REPEAT_FIELDS = ("title", "recurrence", "every_minutes", "local_time", "timezone", "weekday", "run_at", "binding")
_ACTIONS = {"pause", "resume", "stop", "delete"}


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _deny(status):
    abort(_private(make_response("", status)))


def _identity():
    if session.get("web_export_read_only"):
        _deny(403)
    db = get_db()
    owner, version = int(g.user["id"]), int(g.user["auth_version"])
    try:
        require_current_owner(db, owner, version)
    except PermissionError:
        _deny(403)
    return db, owner, version


def _form(fields, *, optional=()):
    if (not set(fields).difference(optional) <= set(request.form) <= {*fields, "_csrf_token"}
            or any(len(request.form.getlist(key)) != 1 for key in request.form)):
        _deny(400)
    return tuple(request.form.get(key, "") for key in fields)


def _revision(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 19 or not 1 <= int(value) < 2**63:
        _deny(400)
    return int(value)


def _get(db, owner, version, draft_id):
    try:
        return get_schedule(db, owner, version, draft_id)
    except LookupError:
        _deny(404)
    except PermissionError:
        _deny(403)


def _repeat_token(owner, version, kind, source_id, source):
    content = json.dumps([owner, version, kind, source_id, source], sort_keys=True).encode("utf-8")
    return hmac.new(str(current_app.config["SECRET_KEY"]).encode("utf-8"),
                    b"agent-schedule-repeat-v1\0" + content, hashlib.sha256).hexdigest()


def _repeat_get(db, owner, version, kind, source_id):
    try:
        return repeat_source(db, owner, version, kind, source_id)
    except PermissionError:
        _deny(403)
    except LookupError:
        _deny(404)


_INVALID_FIELDS = {
    "invalid agent schedule reference": "profile_id", "invalid title": "title", "invalid prompt": "prompt",
    "invalid recurrence": "recurrence", "invalid interval": "every_minutes", "invalid elapsed recurrence": "every_minutes",
    "invalid daily wall time": "local_time", "invalid recurrence wall time": "local_time",
    "invalid timezone": "timezone", "invalid schedule timezone": "timezone", "invalid weekly ISO weekday": "weekday",
    "invalid one-time schedule UTC instant": "run_at", "one-time schedule must be in the future": "run_at",
}


def _bounded_text(value, chars, byte_limit, *, multiline=False):
    """Only re-render bounded plain text; Jinja escaping stays enabled."""
    if len(value) > chars or any((ord(char) < 32 and (not multiline or char not in "\r\n\t"))
                                 or ord(char) == 127 for char in value):
        return ""
    try:
        return value if len(value.encode("utf-8")) <= byte_limit else ""
    except UnicodeError:
        return ""


def _recover_form(submitted, profiles, repeat, invalid_field):
    if submitted is None:
        return None, invalid_field
    data = {
        "title": _bounded_text(submitted["title"], 120, 480),
        "recurrence": submitted["recurrence"] if submitted["recurrence"] in {"daily", "interval", "weekly", "once"} else "",
        "weekday": submitted["weekday"] if re.fullmatch(r"[1-7]", submitted["weekday"]) else "",
        "every_minutes": submitted["every_minutes"] if re.fullmatch(r"-?[0-9]{1,5}", submitted["every_minutes"]) else "",
        "local_time": submitted["local_time"] if re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", submitted["local_time"]) else "",
        "timezone": _bounded_text(submitted["timezone"], 80, 320),
        "run_at": _bounded_text(submitted["run_at"], 16, 16),
    }
    if repeat is None:
        own_profile = submitted["profile_id"] in {profile["profile_id"] for profile in profiles}
        data["profile_id"] = submitted["profile_id"] if own_profile else ""
        data["prompt"] = _bounded_text(submitted["prompt"], 4096, 4096, multiline=True) if own_profile else ""
        if not own_profile:
            invalid_field = "profile_id"
    return data, invalid_field


def _render(db, owner, version, *, editing=None, error=False, repeat=None, submitted=None, invalid_field=None):
    try:
        rows, profiles = list_schedules(db, owner, version), [dict(row) for row in list_drafts(db, owner)]
        recovery, invalid_field = _recover_form(submitted, profiles, repeat, invalid_field)
        response = _private(make_response(render_template(
            "chat/agent_schedule_drafts.html", drafts=rows, profiles=profiles, editing=editing, error=error, repeat=repeat,
            recovery=recovery, invalid_field=invalid_field,
        ), 400 if error else 200))
        # Recheck account, results and profile bindings after rendering.
        if (list_schedules(db, owner, version) != rows
                or [dict(row) for row in list_drafts(db, owner)] != profiles
                or (editing is not None and _get(db, owner, version, editing["draft_id"]) != editing)
                or (repeat is not None and _repeat_get(db, owner, version, repeat["kind"], repeat["source_id"]) != repeat["source"])):
            _deny(409)
        return response
    except PermissionError:
        _deny(403)


def _saved():
    flash("Draft saved; no execution is active." if g.language == "en" else "Entwurf gespeichert; keine Ausführung aktiv.")
    return _private(redirect(url_for("chat.agent_schedule_drafts"), code=303))


@login_required
def agent_schedule_drafts():
    db, owner, version = _identity()
    if request.method == "POST":
        fields = _form(_FIELDS, optional=("weekday", "run_at"))
        try:
            create_schedule(db, owner, version, make_values(*fields))
        except PermissionError:
            _deny(403)
        except LookupError:
            _deny(404)
        except ValueError as exc:
            return _render(db, owner, version, error=True, submitted=dict(zip(_FIELDS, fields)),
                           invalid_field=_INVALID_FIELDS.get(str(exc)))
        return _saved()
    return _render(db, owner, version)


@login_required
def agent_schedule_edit(draft_id):
    db, owner, version = _identity()
    editing = _get(db, owner, version, draft_id)
    if request.method == "POST":
        *fields, raw_revision = _form((*_FIELDS, "revision"), optional=("weekday", "run_at"))
        revision = _revision(raw_revision)
        if editing["revision"] != revision or editing["state"] == "stopped":
            _deny(409)
        try:
            values = make_values(*fields)
        except ValueError as exc:
            return _render(db, owner, version, editing=editing, error=True, submitted=dict(zip(_FIELDS, fields)),
                           invalid_field=_INVALID_FIELDS.get(str(exc)))
        try:
            update_schedule(db, owner, version, draft_id, revision, values)
        except PermissionError:
            _deny(403)
        except LookupError:
            _deny(404)
        except ExpiredSchedule:
            return _render(db, owner, version, editing=editing, error=True, submitted=dict(zip(_FIELDS, fields)),
                           invalid_field="run_at")
        except ValueError:
            # A concurrent change/stop cannot refresh an obsolete edit revision.
            _deny(409)
        return _saved()
    return _render(db, owner, version, editing=editing)


@login_required
def agent_schedule_action(draft_id, action):
    db, owner, version = _identity()
    _get(db, owner, version, draft_id)
    if action not in _ACTIONS:
        _deny(404)
    if action == "delete":
        revision, confirmation = _form(("revision", "confirm_delete"))
        if confirmation != "1":
            _deny(400)
    else:
        revision, = _form(("revision",))
    try:
        change_schedule(db, owner, version, draft_id, _revision(revision), action)
    except PermissionError:
        _deny(403)
    except LookupError:
        _deny(404)
    except ValueError:
        _deny(409)
    return _saved()


@login_required
def agent_schedule_repeat(kind, source_id):
    db, owner, version = _identity()
    source = _repeat_get(db, owner, version, kind, source_id)
    binding = _repeat_token(owner, version, kind, source_id, source)
    context = {"kind": kind, "source_id": source_id, "source": source, "binding": binding,
               "title": source["title"] or ("Repeat request" if g.language == "en" else "Anfrage wiederholen")}
    if request.method == "POST":
        title, recurrence, minutes, local_time, zone, weekday, run_at, submitted = _form(_REPEAT_FIELDS, optional=("weekday", "run_at"))
        if len(submitted) != 64 or not submitted.isascii() or not hmac.compare_digest(binding, submitted):
            _deny(409)
        try:
            values = make_values(source["profile"]["profile_id"], title, source["prompt"], recurrence, minutes, local_time, zone, weekday, run_at)
            create_schedule(db, owner, version, values, repeat=(kind, source_id, source))
        except PermissionError:
            _deny(403)
        except LookupError:
            _deny(409)
        except ValueError as exc:
            return _render(db, owner, version, repeat=context, error=True,
                           submitted=dict(zip(_REPEAT_FIELDS[:-1], (title, recurrence, minutes, local_time, zone, weekday, run_at))),
                           invalid_field=_INVALID_FIELDS.get(str(exc)))
        return _saved()
    return _render(db, owner, version, repeat=context)


def register_agent_schedule_routes(bp):
    bp.add_url_rule("/agent-schedules", view_func=agent_schedule_drafts, methods=("GET", "POST"))
    bp.add_url_rule("/agent-schedules/repeat/<kind>/<source_id>", view_func=agent_schedule_repeat, methods=("GET", "POST"))
    bp.add_url_rule("/agent-schedules/<draft_id>", view_func=agent_schedule_edit, methods=("GET", "POST"))
    bp.add_url_rule("/agent-schedules/<draft_id>/<action>", view_func=agent_schedule_action, methods=("POST",))

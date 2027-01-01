"""Private agent profile drafts in the existing Chat UI; no inference routes."""
from flask import abort, flash, g, make_response, redirect, render_template, request, session, url_for

from .access_control import is_admin
from .agent_profile_drafts import (PROVIDERS, ROLES, ProfileChangedError, create_draft, draft_fingerprint,
                                   get_draft, list_drafts, remove_draft, update_draft)
from .auth import login_required
from .db import get_db


_FIELDS = ("name", "role", "provider", "model")


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _deny(status):
    abort(_private(make_response("", status)))


def _form(fields):
    if (request.query_string or request.files or not set(fields) <= set(request.form) <= {*fields, "_csrf_token"}
            or any(len(request.form.getlist(key)) != 1 for key in request.form)):
        _deny(400)
    return tuple(request.form[key] for key in fields)


def _owner():
    if session.get("web_export_read_only"):
        _deny(403)
    db = get_db()
    owner, version = int(g.user["id"]), int(g.user["auth_version"])
    if db.execute("SELECT 1 FROM user WHERE id=? AND is_disabled=0 AND auth_version=?", (owner, version)).fetchone() is None:
        _deny(403)
    return db, owner, version


def _render(db, owner, *, editing=None, error=False, conflict=False):
    response = _private(make_response(render_template(
        "chat/agent_profiles.html", profiles=list_drafts(db, owner), editing=editing,
        providers=PROVIDERS, roles=ROLES, setup_allowed=is_admin(g.user), error=error, conflict=conflict,
        edit_revision=draft_fingerprint(editing) if editing is not None else None,
    ), 409 if conflict else 400 if error else 200))
    _owner()
    return response


def _saved(message_de, message_en):
    flash(message_en if g.language == "en" else message_de)
    return _private(redirect(url_for("chat.agent_profiles"), code=303))


@login_required
def agent_profiles():
    db, owner, version = _owner()
    if request.method == "POST":
        values = _form(_FIELDS)
        try:
            create_draft(db, owner, version, values)
        except PermissionError:
            _deny(403)
        except ValueError:
            return _render(db, owner, error=True)
        return _saved("Agentenentwurf gespeichert.", "Agent draft saved.")
    return _render(db, owner)


@login_required
def agent_profile_edit(profile_id):
    db, owner, version = _owner()
    profile = get_draft(db, owner, profile_id)
    if profile is None:
        _deny(404)
    if request.method == "POST":
        *values, revision = _form((*_FIELDS, "revision"))
        try:
            changed = update_draft(db, owner, version, profile_id, tuple(values), expected_revision=revision)
        except PermissionError:
            _deny(403)
        except ProfileChangedError:
            current = get_draft(db, owner, profile_id)
            if current is None:
                _deny(404)
            return _render(db, owner, editing=current, conflict=True)
        except ValueError:
            return _render(db, owner, editing=profile, error=True)
        if not changed:
            _deny(404)
        return _saved("Agentenentwurf aktualisiert.", "Agent draft updated.")
    return _render(db, owner, editing=profile)


@login_required
def agent_profile_remove(profile_id):
    db, owner, version = _owner()
    if get_draft(db, owner, profile_id) is None:
        _deny(404)
    confirmation, revision = _form(("confirm_remove", "revision"))
    if confirmation != "1":
        _deny(400)
    try:
        removed = remove_draft(db, owner, version, profile_id, expected_revision=revision)
    except PermissionError:
        _deny(403)
    except ProfileChangedError:
        current = get_draft(db, owner, profile_id)
        if current is None:
            _deny(404)
        return _render(db, owner, editing=current, conflict=True)
    if not removed:
        _deny(404)
    return _saved("Agentenentwurf entfernt.", "Agent draft removed.")


def register_agent_profile_routes(bp):
    bp.add_url_rule("/agents", view_func=agent_profiles, methods=("GET", "POST"))
    bp.add_url_rule("/agents/<profile_id>", view_func=agent_profile_edit, methods=("GET", "POST"))
    bp.add_url_rule("/agents/<profile_id>/remove", view_func=agent_profile_remove, methods=("POST",))

"""Authenticated local history view only; no export or public mutation route."""
from flask import abort, g, make_response, render_template, request, session

from .auth import login_required
from .db import get_db
from .private_agent_transcripts import list_private_threads, read_private_thread


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _deny(status):
    abort(_private(make_response("", status)))


@login_required
def private_agent_history(thread_id):
    # The generic PDF/PNG renderer authenticates as an account. It is not
    # authorized to export private local draft content.
    if session.get("web_export_read_only"):
        _deny(403)
    owner_id, auth_version = int(g.user["id"]), int(g.user["auth_version"])
    db = get_db()
    try:
        thread = read_private_thread(db, owner_id, auth_version, thread_id)
        reply = _private(make_response(render_template("chat/private_agent_history.html", thread=thread)))
        # Do not release private content if the account was revoked or the
        # exact projection changed while the response was being rendered.
        if read_private_thread(db, owner_id, auth_version, thread_id) != thread:
            _deny(409)
    except PermissionError:
        _deny(403)
    except LookupError:
        _deny(404)
    return reply


@login_required
def private_agent_history_list():
    if session.get("web_export_read_only"):
        _deny(403)
    if request.query_string:
        _deny(400)
    owner_id, auth_version = int(g.user["id"]), int(g.user["auth_version"])
    db = get_db()
    try:
        threads = list_private_threads(db, owner_id, auth_version)
        reply = _private(make_response(render_template("chat/private_agent_history_list.html", threads=threads)))
        if list_private_threads(db, owner_id, auth_version) != threads:
            _deny(409)
    except PermissionError:
        _deny(403)
    return reply


def register_private_agent_transcript_routes(bp):
    bp.add_url_rule("/private-agent", view_func=private_agent_history_list, methods=("GET",))
    bp.add_url_rule("/private-agent/<thread_id>", view_func=private_agent_history, methods=("GET",))

"""Explicit admin-owned anonymous loopback first turn; no automatic networking."""
import hashlib
import hmac
import json
import re
from threading import BoundedSemaphore
from flask import abort, current_app, g, make_response, redirect, render_template, request, session, url_for
from werkzeug.wsgi import LimitedStream
from .agent_loopback_provider import configured_loopback, manual_reply, MAX_PROMPT_BYTES, valid_text
from .agent_profile_drafts import get_draft
from .auth import login_required
from .contextflow.vision import VisionError
from .db import get_db
from .private_agent_first_turn import before_dispatch, claim_first_turn, current_admin, existing_turn, finish_first_turn

_SLOT = BoundedSemaphore(1)
_FORM_LIMITS = {"chat.agent_local_first_turn": 16 * 1024, "chat.agent_profiles": 4096,
                "chat.agent_profile_edit": 4096, "chat.agent_profile_remove": 4096,
                "chat.agent_schedule_drafts": 16 * 1024, "chat.agent_schedule_edit": 16 * 1024,
                "chat.agent_schedule_action": 4096, "chat.agent_schedule_repeat": 4096}


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _deny(status):
    messages = {
        400: ("Ungültige oder zu große Anfrage; es wurde nichts gesendet.", "Invalid or oversized request; nothing was sent."),
        409: ("Einrichtung, Entwurf oder Anfrage ist nicht mehr verfügbar. Bitte erneut öffnen.", "Configuration, draft or request is no longer available. Open it again."),
        411: ("Die Größe der Anfrage fehlt. Bitte das Formular erneut öffnen.", "Request size is missing. Open the form again."),
        413: ("Anfrage zu groß. Bitte kürzeren Text senden.", "Request too large. Send shorter text."),
        415: ("Bitte nur Text senden, keine Anhänge.", "Send text only, without attachments."),
        503: ("Ein anderer Test läuft gerade. Es wurde kein weiterer Versuch gestartet.", "Another test is in progress. No further attempt was started."),
    }
    body = messages.get(status, ("", ""))[1 if getattr(g, "language", "de") == "en" else 0]
    abort(_private(make_response(body, status)))


def limit_request():
    """Reject non-form, unbounded and multipart bodies before global CSRF parses them."""
    endpoint_limit = _FORM_LIMITS.get(request.endpoint)
    if endpoint_limit is None:
        return
    if request.query_string:
        _deny(400)
    if request.method != "POST":
        return
    if request.mimetype != "application/x-www-form-urlencoded":
        _deny(415)
    if request.headers.get("Transfer-Encoding"):
        _deny(413)
    size = request.content_length
    if size is None:
        _deny(411)
    configured = request.max_content_length
    limit = endpoint_limit if configured is None else min(endpoint_limit, configured)
    if size > limit:
        _deny(413)
    if type(request._get_current_object()).max_content_length.fset is not None:
        request.max_content_length = limit
    elif "wsgi.input_terminated" in request.environ:
        request.environ["wsgi.input"] = LimitedStream(request.environ["wsgi.input"], limit, is_max=True)
    request.max_form_memory_size = limit


def _history(thread_id):
    return _private(redirect(url_for("chat.private_agent_history", thread_id=thread_id), code=303))


def _token(owner, version, profile, choice):
    content = json.dumps([owner, version, dict(profile), choice.endpoint, choice.target, choice.model, choice.protocol, choice.timeout, choice.revision], sort_keys=True).encode("utf-8")
    return hmac.new(str(current_app.config["SECRET_KEY"]).encode("utf-8"), b"agent-loopback-first-turn-v1\0" + content, hashlib.sha256).hexdigest()


@login_required
def agent_local_first_turn(profile_id):
    if session.get("web_export_read_only"):
        _deny(403)
    db, owner, version = get_db(), int(g.user["id"]), int(g.user["auth_version"])
    try:
        current_admin(db, owner, version)
    except PermissionError:
        _deny(403)
    profile = get_draft(db, owner, profile_id)
    if profile is None:
        _deny(404)
    choice = configured_loopback(profile, current_app.config)
    found = existing_turn(db, owner, profile_id)
    if request.method == "GET":
        if found:
            return _history(found)
        response = _private(make_response(render_template("chat/agent_local_first_turn.html", profile=profile, choice=choice,
                                                           token=_token(owner, version, profile, choice) if choice else "")))
        try:
            current_admin(db, owner, version)
        except PermissionError:
            _deny(403)
        if dict(get_draft(db, owner, profile_id) or {}) != dict(profile):
            _deny(409)
        return response
    fields = {"prompt", "consent", "binding"}
    if (request.query_string or request.files or set(request.form) not in (fields, fields | {"_csrf_token"})
            or any(len(request.form.getlist(key)) != 1 for key in request.form)
            or request.form["consent"] != "1" or not re.fullmatch(r"[0-9a-f]{64}", request.form["binding"], re.ASCII)
            or not valid_text(request.form["prompt"], MAX_PROMPT_BYTES)):
        _deny(400)
    if found:
        return _history(found)
    if choice is None or not hmac.compare_digest(request.form["binding"], _token(owner, version, profile, choice)):
        _deny(409)
    if not _SLOT.acquire(blocking=False):
        _deny(503)
    try:
        def same_config():
            return configured_loopback(profile, current_app.config) == choice
        thread_id, claimed = claim_first_turn(db, owner, version, profile, choice, request.form["prompt"])
        if not claimed or not before_dispatch(db, owner, version, thread_id, profile, same_config):
            return _history(thread_id)
        try:
            answer = manual_reply(choice, request.form["prompt"])
        except (VisionError, ValueError, OSError):
            answer = None
        finish_first_turn(db, owner, version, thread_id, profile, same_config, answer)
        return _history(thread_id)
    except PermissionError:
        _deny(403)
    except (LookupError, ValueError):
        _deny(409)
    finally:
        _SLOT.release()


def register_agent_local_first_turn(bp):
    bp.add_url_rule("/agents/<profile_id>/local-turn", view_func=agent_local_first_turn, methods=("GET", "POST"))

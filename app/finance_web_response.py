"""Shared private finance response and current-session checks."""
from flask import g, make_response, session

from .access_control import has_feature
from .db import get_db


def private_finance_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def finance_session_is_current(*, documents: bool = False) -> bool:
    actor = get_db().execute(
        "SELECT id, username, is_admin, is_disabled, auth_version FROM user WHERE id = ?",
        (g.user["id"],),
    ).fetchone()
    return bool(actor is not None and actor["username"] == str(g.user["username"])
                and actor["auth_version"] == session.get("auth_version")
                and has_feature(actor, "contacts")
                and (not documents or has_feature(actor, "documents")))


def finance_access_denied_response():
    message = "Access denied." if g.language == "en" else "Zugriff verweigert."
    return private_finance_response(make_response(message, 403))

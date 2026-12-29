"""Local financial source identities, separate from balances and credentials."""
from __future__ import annotations

import re
import unicodedata
from uuid import uuid4

PROVIDERS = {"amazon": "Amazon", "paypal": "PayPal"}
USES = {"private", "business"}
PROFILE_LIMIT = 100
_PROFILE_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)


def ensure_source_profiles(db):
    db.execute("""CREATE TABLE IF NOT EXISTS finance_source_profile (
        id TEXT PRIMARY KEY NOT NULL,
        user_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
        provider TEXT NOT NULL CHECK(provider IN ('amazon', 'paypal')),
        usage TEXT NOT NULL CHECK(usage IN ('private', 'business')),
        label TEXT NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS finance_source_profile_owner
                  ON finance_source_profile(user_id, provider, usage, label)""")


def list_source_profiles(db, user_id, usage=""):
    return db.execute(
        """SELECT id, provider, usage, label FROM finance_source_profile
           WHERE user_id=? AND (?='' OR usage=?)
           ORDER BY provider, usage, label COLLATE NOCASE, id""",
        (user_id, usage, usage),
    ).fetchall()


def source_profile_display_refs(profiles) -> dict[str, str]:
    """Distinguish ambiguous owner-scoped display names without renaming profiles."""
    groups = {}
    for profile in profiles:
        key = (profile["provider"], profile["usage"], unicodedata.normalize("NFC", profile["label"]).casefold())
        groups.setdefault(key, []).append(profile["id"])
    refs = {}
    for ids in groups.values():
        if len(ids) < 2:
            continue
        # The stored UUID is already in the authorized source URL. Extend only
        # when a short suffix collides; deterministic within the visible group.
        width = next((length for length in range(6, 33)
                      if len({value[-length:] for value in ids}) == len(ids)), 32)
        refs.update({value: value[-width:] for value in ids})
    return refs


def lookup_source_profile(db, user_id, profile_id, provider):
    if not isinstance(profile_id, str) or not _PROFILE_ID.fullmatch(profile_id):
        return None
    return db.execute(
        """SELECT id, provider, usage, label FROM finance_source_profile
           WHERE id=? AND user_id=? AND provider=?""",
        (profile_id, user_id, provider),
    ).fetchone()


def add_source_profile(db, user_id, provider, usage, label):
    label = label.strip()
    if (provider not in PROVIDERS or usage not in USES or not 1 <= len(label) <= 80
            or any(ord(char) < 32 or ord(char) == 127 for char in label)):
        raise ValueError("invalid source profile")
    profile_id = uuid4().hex
    try:
        # Flask owns this handle; a connection context would close it before response auditing.
        cursor = db.execute(
            """INSERT INTO finance_source_profile(id, user_id, provider, usage, label)
               SELECT ?, ?, ?, ?, ?
               WHERE (SELECT count(*) FROM finance_source_profile WHERE user_id=?) < ?""",
            (profile_id, user_id, provider, usage, label, user_id, PROFILE_LIMIT),
        )
        if cursor.rowcount != 1:
            raise ValueError("source profile limit")
        db.commit()
    except Exception:
        db.rollback()
        raise
    return profile_id


def source_profiles_view():
    from flask import abort, g, make_response, redirect, render_template, request, url_for
    from .db import get_db
    from .finance_web_response import finance_access_denied_response, finance_session_is_current

    if not finance_session_is_current():
        return finance_access_denied_response()
    user_id = g.user["id"]
    db = get_db()
    filters = request.args.getlist("usage")
    if len(filters) > 1 or (filters and filters[0] not in USES):
        abort(400)
    usage = filters[0] if filters else ""
    if request.method == "POST":
        fields = tuple(request.form.getlist(key) for key in ("provider", "usage", "label"))
        if any(len(values) != 1 for values in fields):
            abort(400)
        try:
            add_source_profile(db, user_id, *(values[0] for values in fields))
        except ValueError:
            error = True
        else:
            response = redirect(url_for(".source_profiles_view"), code=303)
            response.headers["Cache-Control"] = "private, no-store"
            return response
    else:
        error = False
    profiles = [dict(row) for row in list_source_profiles(db, user_id, usage)]
    refs = source_profile_display_refs(profiles)
    response = make_response(render_template(
        "finance/source_profiles.html", profiles=[{**row, "display_ref": refs.get(row["id"], "")}
                                                  for row in profiles],
        providers=PROVIDERS, selected_usage=usage, error=error,
    ), 400 if error else 200)
    if not finance_session_is_current():
        return finance_access_denied_response()
    if [dict(row) for row in list_source_profiles(db, user_id, usage)] != profiles:
        message = ("Sources changed. Reload the page." if g.language == "en"
                   else "Quellen wurden geändert. Bitte Seite neu laden.")
        response = make_response(message, 409)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

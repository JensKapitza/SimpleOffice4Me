"""Supported interface languages and local return paths."""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

# Bare language tags identify the UI catalog. A representative flag is only a
# visual aid; the country does not restrict where a language can be used.
LANGUAGES = {
    "de": ("🇩🇪", "Deutsch", {"de": "Deutsch", "en": "German"}),
    "en": ("🇬🇧", "English", {"de": "Englisch", "en": "English"}),
}


def supported_language(value) -> str | None:
    raw = str(value or "").strip().lower()
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", raw):
        return None
    language = raw.split("-", 1)[0]
    return language if language in LANGUAGES else None


def account_language(user) -> str | None:
    if user is not None and "interface_language" in user.keys():
        return supported_language(user["interface_language"])
    return None


def login_language(user, session_state) -> str | None:
    """A signed-out greeting is not a preference for a different account."""
    preferred = account_language(user)
    if preferred or session_state.get("simpleoffice_language_logout_hint"):
        return preferred
    return supported_language(session_state.get("simpleoffice_language"))


def save_account_language(user, language: str) -> None:
    from .db import get_db

    if user is not None and language in LANGUAGES:
        db = get_db()
        db.execute("UPDATE user SET interface_language=? WHERE id=?", (language, user["id"]))
        db.commit()


def language_options(current: str) -> list[dict[str, str]]:
    lang = supported_language(current) or "en"
    return [
        {"code": code, "flag": flag, "native_name": native, "display_name": names[lang]}
        for code, (flag, native, names) in LANGUAGES.items()
    ]


def safe_language_return(value: str) -> str | None:
    """Return only a local path with an optional query, not an external URL."""
    if len(value) > 2048:
        return None
    decoded = unquote(value)
    if (not value.startswith("/") or decoded.startswith("//") or "\\" in decoded
            or any(ord(char) < 32 or ord(char) == 127 for char in decoded)):
        return None
    target = urlsplit(value)
    if target.scheme or target.netloc or target.fragment:
        return None
    return value

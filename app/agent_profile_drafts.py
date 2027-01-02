"""Owner-bound profile metadata; no provider credentials, grants or execution."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from uuid import UUID, uuid4

PROVIDERS = {
    "local": ("Ollama (lokal)", "Ollama (local)"),
    "openai": ("OpenAI / ChatGPT-Modelle", "OpenAI / ChatGPT models"),
    "meta": ("Meta Muse Spark (Contributor-Demo)", "Meta Muse Spark (Contributor demo)"),
    "compatible": ("OpenAI-kompatibler Anbieter", "OpenAI-compatible provider"),
}
ROLES = {
    "assistant": ("Persönlicher Assistent", "Personal assistant"),
    "development": ("Entwicklung", "Development"),
    "ux": ("UX / Bedienung", "UX / usability"),
    "qa": ("Qualitätssicherung", "Quality assurance"),
    "security": ("Sicherheit", "Security"),
    "bookkeeping": ("Buchhaltung", "Bookkeeping"),
}
MAX_PROFILES = 32
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}", re.ASCII)


def ensure_agent_profile_drafts(db):
    db.execute("""CREATE TABLE IF NOT EXISTS agent_profile_draft (
        profile_id TEXT PRIMARY KEY NOT NULL,
        owner_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
        name TEXT NOT NULL COLLATE NOCASE,
        role TEXT NOT NULL CHECK(role IN ('assistant','development','ux','qa','security','bookkeeping')),
        provider TEXT NOT NULL CHECK(provider IN ('local','openai','meta','compatible')),
        model TEXT NOT NULL DEFAULT '',
        UNIQUE(owner_id,name)
    )""")
    # Future private transcript/automation references must bind both owner and ID.
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS agent_profile_draft_owner_ref "
               "ON agent_profile_draft(owner_id,profile_id)")


def profile_id_valid(value: str) -> bool:
    try:
        return isinstance(value, str) and len(value) == 36 and str(UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def profile_values(name: str, role: str, provider: str, model: str) -> tuple[str, str, str, str]:
    if not all(isinstance(value, str) for value in (name, role, provider, model)):
        raise ValueError("invalid profile draft")
    name = name.strip()
    model = model.strip()
    if (not 1 <= len(name) <= 80 or any(unicodedata.category(char).startswith("C") for char in name)
            or role not in ROLES or provider not in PROVIDERS or (model and not _MODEL_ID.fullmatch(model))):
        raise ValueError("invalid profile draft")
    return name, role, provider, model


def list_drafts(db, owner_id: int):
    return db.execute("SELECT profile_id,name,role,provider,model FROM agent_profile_draft "
                      "WHERE owner_id=? ORDER BY name COLLATE NOCASE,profile_id", (owner_id,)).fetchall()


def get_draft(db, owner_id: int, profile_id: str):
    if not profile_id_valid(profile_id):
        return None
    return db.execute("SELECT profile_id,name,role,provider,model FROM agent_profile_draft "
                      "WHERE profile_id=? AND owner_id=?", (profile_id, owner_id)).fetchone()


@contextmanager
def _current_owner_write(db, owner_id: int, auth_version: int):
    db.execute("BEGIN IMMEDIATE")
    try:
        current = db.execute("SELECT 1 FROM user WHERE id=? AND is_disabled=0 AND auth_version=?",
                             (owner_id, auth_version)).fetchone()
        if current is None:
            raise PermissionError("account unavailable")
        yield
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        raise ValueError("profile draft unavailable or duplicate") from None
    except BaseException:
        db.rollback()
        raise


def create_draft(db, owner_id: int, auth_version: int, values: tuple[str, str, str, str]) -> str:
    profile_id = str(uuid4())
    with _current_owner_write(db, owner_id, auth_version):
        name, role, provider, model = profile_values(*values)
        count = db.execute("SELECT count(*) FROM agent_profile_draft WHERE owner_id=?", (owner_id,)).fetchone()[0]
        if count >= MAX_PROFILES:
            raise ValueError("profile draft limit")
        db.execute("INSERT INTO agent_profile_draft(profile_id,owner_id,name,role,provider,model) VALUES(?,?,?,?,?,?)",
                   (profile_id, owner_id, name, role, provider, model))
    return profile_id


class ProfileChangedError(ValueError):
    """The submitted edit no longer describes the current profile."""


def draft_fingerprint(profile) -> str:
    """Optimistic edit precondition, not an authorization credential."""
    fields = [profile[key] for key in ("profile_id", "name", "role", "provider", "model")]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode("ascii")).hexdigest()


def update_draft(db, owner_id: int, auth_version: int, profile_id: str,
                 values: tuple[str, str, str, str], *, expected_revision: str | None = None) -> bool:
    with _current_owner_write(db, owner_id, auth_version):
        if expected_revision is not None:
            current = get_draft(db, owner_id, profile_id)
            if current is None:
                return False
            if expected_revision != draft_fingerprint(current):
                raise ProfileChangedError("profile draft changed")
        name, role, provider, model = profile_values(*values)
        updated = db.execute("UPDATE agent_profile_draft SET name=?,role=?,provider=?,model=? WHERE profile_id=? AND owner_id=?",
                             (name, role, provider, model, profile_id, owner_id)).rowcount
    return updated == 1


def remove_draft(db, owner_id: int, auth_version: int, profile_id: str,
                 *, expected_revision: str | None = None) -> bool:
    with _current_owner_write(db, owner_id, auth_version):
        if expected_revision is not None:
            current = get_draft(db, owner_id, profile_id)
            if current is None:
                return False
            if expected_revision != draft_fingerprint(current):
                raise ProfileChangedError("profile draft changed")
        removed = db.execute("DELETE FROM agent_profile_draft WHERE profile_id=? AND owner_id=?",
                             (profile_id, owner_id)).rowcount
    return removed == 1

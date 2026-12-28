"""Provider-independent private draft transcripts in the existing account database.

No ordinary room, participant, message, attachment or federated record is
created. No public write API, provider call, tool invocation or job dispatch is
implemented here. Profile removal retires the thread's write binding, retaining
owner-visible history; owner deletion cascades from the existing user table.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from uuid import uuid4

from .agent_profile_drafts import get_draft

MAX_THREADS = 64
MAX_ENTRIES = 200
MAX_BODY_BYTES = 16 * 1024
_THREAD_ID = re.compile(r"agent-[0-9a-f]{32}", re.ASCII)


def ensure_private_agent_transcripts(db):
    # Use execute, not executescript: schema initialization must not implicitly
    # commit other migrations on the shared Flask-owned connection.
    db.execute("""CREATE TABLE IF NOT EXISTS private_agent_thread (
        thread_id TEXT PRIMARY KEY NOT NULL CHECK(length(thread_id)=38 AND substr(thread_id,1,6)='agent-' AND substr(thread_id,7) NOT GLOB '*[^0-9a-f]*'),
        kind TEXT NOT NULL DEFAULT 'private_agent' CHECK(kind='private_agent'),
        owner_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
        profile_ref TEXT NOT NULL,
        profile_id TEXT REFERENCES agent_profile_draft(profile_id) ON DELETE SET NULL,
        CHECK(profile_id IS NULL OR profile_id=profile_ref)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS private_agent_thread_owner ON private_agent_thread(owner_id)""")
    db.execute("""CREATE TABLE IF NOT EXISTS private_agent_entry (
        entry_id TEXT PRIMARY KEY NOT NULL CHECK(length(entry_id)=44 AND substr(entry_id,1,12)='agent-entry-' AND substr(entry_id,13) NOT GLOB '*[^0-9a-f]*'),
        thread_id TEXT NOT NULL REFERENCES private_agent_thread(thread_id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL CHECK(ordinal BETWEEN 1 AND 200),
        kind TEXT NOT NULL DEFAULT 'owner_draft' CHECK(kind='owner_draft'),
        body TEXT NOT NULL CHECK(length(CAST(body AS BLOB)) BETWEEN 1 AND 16384),
        UNIQUE(thread_id,ordinal)
    )""")
    # Immutable binding allows the FK to clear only the current profile on
    # explicit profile removal, never transferring the thread to another owner.
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_agent_thread_owner_insert
        BEFORE INSERT ON private_agent_thread
        WHEN NEW.profile_id IS NULL OR NOT EXISTS (
            SELECT 1 FROM agent_profile_draft p WHERE p.profile_id=NEW.profile_id AND p.owner_id=NEW.owner_id
        )
        BEGIN SELECT RAISE(ABORT,'invalid private transcript binding'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_agent_thread_owner_update
        BEFORE UPDATE OF owner_id,profile_ref,profile_id,thread_id,kind ON private_agent_thread
        WHEN NEW.owner_id IS NOT OLD.owner_id OR NEW.profile_ref IS NOT OLD.profile_ref
            OR NEW.thread_id IS NOT OLD.thread_id OR NEW.kind IS NOT OLD.kind
            OR (NEW.profile_id IS NOT OLD.profile_id AND NEW.profile_id IS NOT NULL)
        BEGIN SELECT RAISE(ABORT,'invalid private transcript binding'); END""")


def require_current_owner(db, owner_id: int, auth_version: int) -> None:
    if type(owner_id) is not int or type(auth_version) is not int or not 1 <= owner_id < 2**63 or not 1 <= auth_version < 2**63:
        raise PermissionError("account unavailable")
    if db.execute("SELECT 1 FROM user WHERE id=? AND is_disabled=0 AND auth_version=?",
                  (owner_id, auth_version)).fetchone() is None:
        raise PermissionError("account unavailable")


@contextmanager
def _owner_write(db, owner_id: int, auth_version: int):
    db.execute("BEGIN IMMEDIATE")
    try:
        require_current_owner(db, owner_id, auth_version)
        yield
        db.commit()
    except sqlite3.IntegrityError:
        db.rollback()
        raise ValueError("private transcript unavailable") from None
    except BaseException:
        db.rollback()
        raise


def _thread(db, owner_id: int, thread_id: str):
    if not isinstance(thread_id, str) or not _THREAD_ID.fullmatch(thread_id):
        raise LookupError("private transcript unavailable")
    row = db.execute(
        """SELECT t.thread_id,t.kind,t.profile_ref,t.profile_id,p.name AS profile_name
           FROM private_agent_thread t
           LEFT JOIN agent_profile_draft p ON p.profile_id=t.profile_id AND p.owner_id=t.owner_id
           WHERE t.thread_id=? AND t.owner_id=?""", (thread_id, owner_id),
    ).fetchone()
    if row is None or (row["profile_id"] is not None and row["profile_name"] is None):
        raise LookupError("private transcript unavailable")
    return row


def create_private_thread(db, owner_id: int, auth_version: int, profile_id: str) -> str:
    """Trusted local caller only: explicitly create an empty owner draft thread."""
    thread_id = "agent-" + uuid4().hex
    with _owner_write(db, owner_id, auth_version):
        if get_draft(db, owner_id, profile_id) is None:
            raise LookupError("private transcript unavailable")
        count = db.execute("SELECT count(*) FROM private_agent_thread WHERE owner_id=?", (owner_id,)).fetchone()[0]
        if count >= MAX_THREADS:
            raise ValueError("private transcript limit")
        db.execute("""INSERT INTO private_agent_thread(thread_id,owner_id,profile_ref,profile_id)
                      VALUES(?,?,?,?)""", (thread_id, owner_id, profile_id, profile_id))
    return thread_id


def append_owner_draft(db, owner_id: int, auth_version: int, thread_id: str, body: str) -> str:
    """Save an unsent local draft as-is, without implying an agent received it."""
    if not isinstance(body, str) or not body.strip() or "\x00" in body:
        raise ValueError("invalid private draft")
    try:
        size = len(body.encode("utf-8"))
    except UnicodeError:
        raise ValueError("invalid private draft") from None
    if size > MAX_BODY_BYTES:
        raise ValueError("private draft limit")
    entry_id = "agent-entry-" + uuid4().hex
    with _owner_write(db, owner_id, auth_version):
        thread = _thread(db, owner_id, thread_id)
        if thread["profile_id"] is None:
            raise LookupError("private transcript unavailable")
        ordinal = db.execute("SELECT COALESCE(MAX(ordinal),0)+1 FROM private_agent_entry WHERE thread_id=?",
                             (thread_id,)).fetchone()[0]
        if ordinal > MAX_ENTRIES:
            raise ValueError("private transcript limit")
        db.execute("""INSERT INTO private_agent_entry(entry_id,thread_id,ordinal,body)
                      VALUES(?,?,?,?)""", (entry_id, thread_id, ordinal, body))
    return entry_id


def list_private_threads(db, owner_id: int, auth_version: int) -> list[dict]:
    """Bounded, owner-only metadata; never select prompts, answers or drafts."""
    require_current_owner(db, owner_id, auth_version)
    rows = db.execute(
        """SELECT t.thread_id,t.profile_id,p.name AS profile_name
           FROM private_agent_thread t
           LEFT JOIN agent_profile_draft p ON p.profile_id=t.profile_id AND p.owner_id=t.owner_id
           WHERE t.owner_id=? AND (t.profile_id IS NULL OR p.profile_id IS NOT NULL)
           ORDER BY t.thread_id LIMIT ?""", (owner_id, MAX_THREADS),
    ).fetchall()
    require_current_owner(db, owner_id, auth_version)
    return [{"thread_id": row["thread_id"], "profile_present": row["profile_id"] is not None,
             "profile_name": row["profile_name"]} for row in rows]


def read_private_thread(db, owner_id: int, auth_version: int, thread_id: str) -> dict:
    require_current_owner(db, owner_id, auth_version)
    row = _thread(db, owner_id, thread_id)
    entries = db.execute("""SELECT entry_id,ordinal,kind,body FROM private_agent_entry
                            WHERE thread_id=? ORDER BY ordinal LIMIT ?""", (thread_id, MAX_ENTRIES)).fetchall()
    turn = db.execute("SELECT state,dispatch_started,model,target,prompt,answer FROM private_agent_first_turn WHERE thread_id=?", (thread_id,)).fetchone()
    require_current_owner(db, owner_id, auth_version)
    return {
        "turn": dict(turn) if turn else None,
        "thread_id": row["thread_id"], "kind": row["kind"], "profile_ref": row["profile_ref"],
        "profile_present": row["profile_id"] is not None, "profile_name": row["profile_name"],
        "entries": [dict(entry) for entry in entries],
    }

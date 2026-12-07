"""One-use server-side arming for an explicitly selected local Pico workflow."""

from hashlib import sha256
import json
import re
import secrets
from typing import NamedTuple

EVENT = {"type": "event", "name": "pico.button"}
RULE_ID = re.compile(r"[0-9a-f]{32}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
ARM_SECONDS = 30

DDL = """
CREATE TABLE IF NOT EXISTS v3_pico_arm (
    token_hash TEXT PRIMARY KEY,
    principal TEXT NOT NULL,
    browser TEXT NOT NULL,
    station TEXT NOT NULL,
    profile TEXT NOT NULL,
    bindings TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    UNIQUE(principal, browser, station)
);
CREATE INDEX IF NOT EXISTS ix_pico_arm_expiry ON v3_pico_arm(expires_at);
"""


class RuleSelection(NamedTuple):
    rule_id: str
    version: int


def local_pico_task(rule) -> bool:
    """Only a saved local task may be started, not arbitrary actions or targets."""
    if not rule.enabled or rule.trigger != EVENT or rule.scope or rule.conditions or len(rule.actions) != 1:
        return False
    action = rule.actions[0]
    if set(action) != {"type", "payload"} or action["type"] != "task.create":
        return False
    payload = action["payload"]
    if not isinstance(payload, dict) or set(payload) - {"title", "values"}:
        return False
    title = payload.get("title")
    return isinstance(title, str) and 1 <= len(title.strip()) <= 200 and payload.get("values", {}) == {}


def _digest(token):
    return sha256(token.encode("ascii")).hexdigest()


def arm(db, *, principal, browser, station, profile, bindings, now):
    """Replace only this browser/station's grant; bind each button to an exact revision."""
    if not principal or not browser or not station or not profile or not 1 <= len(bindings) <= 7:
        raise ValueError("invalid arm context")
    for key, selection in bindings.items():
        if key not in tuple("1234567") or not RULE_ID.fullmatch(selection.rule_id) or selection.version < 1:
            raise ValueError("invalid arm binding")
    token = secrets.token_urlsafe(32)
    with db:
        db.execute("DELETE FROM v3_pico_arm WHERE expires_at <= ?", (now,))
        db.execute(
            """INSERT INTO v3_pico_arm(token_hash, principal, browser, station, profile, bindings, expires_at)
               VALUES(?,?,?,?,?,?,?) ON CONFLICT(principal,browser,station) DO UPDATE SET
               token_hash=excluded.token_hash, profile=excluded.profile, bindings=excluded.bindings,
               expires_at=excluded.expires_at""",
            (_digest(token), principal, browser, station, profile, json.dumps(bindings), now + ARM_SECONDS),
        )
        # Bound temporary rows even when many browser sessions arm concurrently.
        db.execute("""DELETE FROM v3_pico_arm WHERE token_hash IN (
                      SELECT token_hash FROM v3_pico_arm WHERE principal=?
                      ORDER BY expires_at DESC, rowid DESC LIMIT -1 OFFSET 32)""", (principal,))
    return token


def consume(db, *, token, principal, browser, station, profile, button, now):
    """Consume once before any action; a wrong session or expired press cannot execute."""
    if not isinstance(token, str) or not TOKEN.fullmatch(token) or button not in tuple("1234567"):
        return None
    with db:
        rows = db.execute(
            """DELETE FROM v3_pico_arm WHERE token_hash=? AND principal=? AND browser=?
               AND station=? AND profile=? AND expires_at>? RETURNING bindings""",
            (_digest(token), principal, browser, station, profile, now),
        ).fetchall()
    if not rows:
        return None
    selection = json.loads(rows[0][0]).get(button)
    return RuleSelection(*selection) if selection else None


def revoke(db, *, principal, station, browser=None, token=None):
    if browser is None:
        with db:
            db.execute("DELETE FROM v3_pico_arm WHERE principal=? AND station=?", (principal, station))
    elif isinstance(token, str) and TOKEN.fullmatch(token):
        with db:
            db.execute("""DELETE FROM v3_pico_arm WHERE principal=? AND station=?
                          AND browser=? AND token_hash=?""", (principal, station, browser, _digest(token)))

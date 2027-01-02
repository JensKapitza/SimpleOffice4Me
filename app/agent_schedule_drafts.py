"""Private, inactive recurring-request drafts; no scheduler or provider dispatch."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import available_timezones

from .agent_profile_drafts import get_draft
from .agent_schedule import JOB_KIND, _latest_slot, _once_instant, _uuid
from .private_agent_transcripts import _owner_write, _thread, require_current_owner


MAX_DRAFTS = 32
STATES = {"draft", "paused", "stopped"}


class ExpiredSchedule(ValueError):
    """A one-time draft reached its deadline before it could be saved."""


def _require_future_once(trigger, now):
    if trigger["recurrence"] == "once" and _once_instant(trigger["run_at"]) <= now:
        raise ExpiredSchedule("one-time schedule must be in the future")


def _validate_schedule_for_write(trigger, now):
    _latest_slot(trigger, now)
    _require_future_once(trigger, now)


def ensure_agent_schedule_drafts(db):
    db.execute("""CREATE TABLE IF NOT EXISTS private_agent_schedule_draft (
        draft_id TEXT PRIMARY KEY NOT NULL,
        owner_id INTEGER NOT NULL REFERENCES user(id) ON DELETE CASCADE,
        profile_id TEXT REFERENCES agent_profile_draft(profile_id) ON DELETE SET NULL,
        title TEXT NOT NULL CHECK(length(title) BETWEEN 1 AND 120),
        prompt TEXT NOT NULL CHECK(length(CAST(prompt AS BLOB)) BETWEEN 1 AND 4096),
        trigger_json TEXT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('draft','paused','stopped')),
        revision INTEGER NOT NULL DEFAULT 1 CHECK(revision>=1)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS agent_schedule_draft_owner ON private_agent_schedule_draft(owner_id)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_schedule_owner_insert
        BEFORE INSERT ON private_agent_schedule_draft
        WHEN NEW.profile_id IS NULL OR NOT EXISTS (
            SELECT 1 FROM agent_profile_draft WHERE owner_id=NEW.owner_id AND profile_id=NEW.profile_id
        ) BEGIN SELECT RAISE(ABORT,'invalid schedule binding'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_schedule_owner_update
        BEFORE UPDATE OF owner_id,draft_id,profile_id ON private_agent_schedule_draft
        WHEN NEW.owner_id IS NOT OLD.owner_id OR NEW.draft_id IS NOT OLD.draft_id OR
            (NEW.profile_id IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM agent_profile_draft WHERE owner_id=NEW.owner_id AND profile_id=NEW.profile_id
            ))
        BEGIN SELECT RAISE(ABORT,'invalid schedule binding'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_schedule_profile_removed
        AFTER UPDATE OF profile_id ON private_agent_schedule_draft
        WHEN OLD.profile_id IS NOT NULL AND NEW.profile_id IS NULL
        BEGIN UPDATE private_agent_schedule_draft SET state='stopped',revision=revision+1
              WHERE draft_id=NEW.draft_id; END""")


def _validate_content(title, prompt):
    if not isinstance(title, str):
        raise ValueError("invalid title")
    title = title.strip()
    if not 1 <= len(title) <= 120 or any(ord(char) < 32 or ord(char) == 127 for char in title):
        raise ValueError("invalid title")
    try:
        title.encode("utf-8")
    except UnicodeError as exc:
        raise ValueError("invalid title") from exc
    if not isinstance(prompt, str) or not prompt.strip() or "\x00" in prompt:
        raise ValueError("invalid prompt")
    try:
        size = len(prompt.encode("utf-8"))
    except UnicodeError as exc:
        raise ValueError("invalid prompt") from exc
    if size > 4096:
        raise ValueError("invalid prompt")
    return title, prompt


def make_values(profile, title, prompt, recurrence, every_minutes, local_time, zone, weekday="", run_at="", *, now=None):
    _uuid(profile)
    title, prompt = _validate_content(title, prompt)
    now = now or datetime.now(timezone.utc)
    common = {"type": "schedule", "name": JOB_KIND, "recurrence": recurrence}
    if recurrence == "once":
        if not isinstance(run_at, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}", run_at):
            raise ValueError("invalid one-time schedule UTC instant")
        due = _once_instant(run_at + ":00+00:00")
        trigger = {**common, "run_at": due.isoformat()}
        _require_future_once(trigger, now)
    elif recurrence == "interval":
        if not re.fullmatch(r"[0-9]{1,5}", every_minutes):
            raise ValueError("invalid interval")
        anchor = now.astimezone(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
        trigger = {**common, "every_minutes": int(every_minutes), "anchor_at": anchor.isoformat()}
    elif recurrence in {"daily", "weekly"}:
        if zone not in available_timezones():
            raise ValueError("invalid timezone")
        trigger = {**common, "timezone": zone, "local_time": local_time}
        if recurrence == "weekly":
            if not isinstance(weekday, str) or not re.fullmatch(r"[1-7]", weekday):
                raise ValueError("invalid weekly ISO weekday")
            trigger["weekday"] = int(weekday)
    else:
        raise ValueError("invalid recurrence")
    _latest_slot(trigger, now)  # same validated recurrence contract as future queue
    return profile, title, prompt, trigger


def _projection(row):
    if row is None:
        raise LookupError("schedule unavailable")
    result = dict(row)
    result["trigger"] = json.loads(result.pop("trigger_json"))
    if result["state"] not in STATES:
        raise ValueError("invalid schedule state")
    _latest_slot(result["trigger"], datetime.now(timezone.utc))
    return result


_SELECT = """SELECT s.draft_id,s.profile_id,s.title,s.prompt,s.trigger_json,s.state,s.revision,
                    p.name AS profile_name
             FROM private_agent_schedule_draft s
             LEFT JOIN agent_profile_draft p ON p.profile_id=s.profile_id AND p.owner_id=s.owner_id"""


def list_schedules(db, owner, version):
    require_current_owner(db, owner, version)
    rows = db.execute(_SELECT + " WHERE s.owner_id=? ORDER BY s.title COLLATE NOCASE,s.draft_id", (owner,)).fetchall()
    return [_projection(row) for row in rows]


def get_schedule(db, owner, version, draft_id):
    require_current_owner(db, owner, version)
    try:
        _uuid(draft_id)
    except ValueError:
        raise LookupError("schedule unavailable") from None
    return _projection(db.execute(_SELECT + " WHERE s.owner_id=? AND s.draft_id=?", (owner, draft_id)).fetchone())


def repeat_source(db, owner, version, kind, source_id):
    """Read only the exact own prompt and current profile; never copy an answer."""
    require_current_owner(db, owner, version)
    if kind == "history":
        thread = _thread(db, owner, source_id)
        profile_id = thread["profile_id"]
        row = db.execute(
            "SELECT prompt FROM private_agent_first_turn WHERE thread_id=? AND profile_ref=?",
            (source_id, profile_id),
        ).fetchone()
        if row is None:
            raise LookupError("repeat source unavailable")
        source = {"prompt": row["prompt"], "title": "", "trigger": {}, "revision": None}
    elif kind == "draft":
        draft = get_schedule(db, owner, version, source_id)
        profile_id = draft["profile_id"]
        source = {key: draft[key] for key in ("prompt", "title", "trigger", "revision")}
    else:
        raise LookupError("repeat source unavailable")
    profile = get_draft(db, owner, profile_id)
    if profile is None:
        raise LookupError("repeat source unavailable")
    require_current_owner(db, owner, version)
    return {**source, "profile": dict(profile)}


def create_schedule(db, owner, version, values, *, repeat=None):
    profile, title, prompt, trigger = values
    draft_id = str(uuid4())  # future opaque prompt_ref, not a workflow rule ID
    with _owner_write(db, owner, version):
        if repeat is not None:
            kind, source_id, expected = repeat
            if (repeat_source(db, owner, version, kind, source_id) != expected
                    or profile != expected["profile"]["profile_id"] or prompt != expected["prompt"]):
                raise LookupError("repeat source changed")
        if get_draft(db, owner, profile) is None:
            raise LookupError("profile unavailable")
        if db.execute("SELECT count(*) FROM private_agent_schedule_draft WHERE owner_id=?", (owner,)).fetchone()[0] >= MAX_DRAFTS:
            raise ValueError("schedule limit")
        # The owner write lock may have waited beyond a one-time deadline.
        _validate_schedule_for_write(trigger, datetime.now(timezone.utc))
        title, prompt = _validate_content(title, prompt)
        db.execute("""INSERT INTO private_agent_schedule_draft
                      (draft_id,owner_id,profile_id,title,prompt,trigger_json,state) VALUES(?,?,?,?,?,?,'draft')""",
                   (draft_id, owner, profile, title, prompt, json.dumps(trigger, sort_keys=True)))
    return draft_id


def update_schedule(db, owner, version, draft_id, revision, values):
    profile, title, prompt, trigger = values
    with _owner_write(db, owner, version):
        current = get_schedule(db, owner, version, draft_id)
        if current["revision"] != revision or current["state"] == "stopped":
            raise ValueError("schedule changed or stopped")
        if get_draft(db, owner, profile) is None:
            raise LookupError("profile unavailable")
        _validate_schedule_for_write(trigger, datetime.now(timezone.utc))
        title, prompt = _validate_content(title, prompt)
        db.execute("""UPDATE private_agent_schedule_draft SET profile_id=?,title=?,prompt=?,trigger_json=?,revision=revision+1
                      WHERE draft_id=? AND owner_id=?""",
                   (profile, title, prompt, json.dumps(trigger, sort_keys=True), draft_id, owner))


def change_schedule(db, owner, version, draft_id, revision, action):
    with _owner_write(db, owner, version):
        current = get_schedule(db, owner, version, draft_id)
        if current["revision"] != revision:
            raise ValueError("schedule changed")
        if action == "delete":
            db.execute("DELETE FROM private_agent_schedule_draft WHERE draft_id=? AND owner_id=?", (draft_id, owner))
            return
        target = {("draft", "pause"): "paused", ("paused", "resume"): "draft",
                  ("draft", "stop"): "stopped", ("paused", "stop"): "stopped"}.get((current["state"], action))
        if target is None or current["profile_id"] is None:
            raise ValueError("invalid schedule transition")
        db.execute("UPDATE private_agent_schedule_draft SET state=?,revision=revision+1 WHERE draft_id=? AND owner_id=?",
                   (target, draft_id, owner))

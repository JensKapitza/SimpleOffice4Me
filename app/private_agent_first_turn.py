"""A single non-retriable explicit turn in the existing private transcript DB."""
from uuid import uuid4
from .agent_profile_drafts import get_draft
from .agent_loopback_provider import MAX_PROMPT_BYTES, valid_text
from .private_agent_transcripts import MAX_THREADS, _owner_write, _thread, require_current_owner


def ensure_private_agent_first_turn(db):
    db.execute("""CREATE TABLE IF NOT EXISTS private_agent_first_turn (
        thread_id TEXT PRIMARY KEY NOT NULL REFERENCES private_agent_thread(thread_id) ON DELETE CASCADE,
        profile_ref TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','completed','failed','cancelled')),
        dispatch_started INTEGER NOT NULL DEFAULT 0 CHECK(dispatch_started IN (0,1)),
        model TEXT NOT NULL, target TEXT NOT NULL,
        prompt TEXT NOT NULL CHECK(length(CAST(prompt AS BLOB)) BETWEEN 1 AND 4096),
        answer TEXT NOT NULL DEFAULT '' CHECK(length(CAST(answer AS BLOB))<=16384),
        CHECK((state='completed' AND dispatch_started=1 AND length(answer)>0) OR (state<>'completed' AND answer=''))
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_agent_turn_binding_insert
        BEFORE INSERT ON private_agent_first_turn WHEN NOT EXISTS (
            SELECT 1 FROM private_agent_thread t WHERE t.thread_id=NEW.thread_id
                AND t.profile_id=NEW.profile_ref AND t.profile_ref=NEW.profile_ref
        ) BEGIN SELECT RAISE(ABORT,'invalid private turn binding'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_agent_turn_immutable
        BEFORE UPDATE ON private_agent_first_turn WHEN NEW.thread_id IS NOT OLD.thread_id
          OR NEW.profile_ref IS NOT OLD.profile_ref OR NEW.prompt IS NOT OLD.prompt
          OR NEW.model IS NOT OLD.model OR NEW.target IS NOT OLD.target
          OR NEW.dispatch_started < OLD.dispatch_started OR OLD.state<>'pending'
        BEGIN SELECT RAISE(ABORT,'immutable private turn'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_agent_turn_profile_changed
        AFTER UPDATE ON agent_profile_draft
        BEGIN UPDATE private_agent_first_turn SET state='cancelled' WHERE profile_ref=OLD.profile_id AND state='pending'; END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS private_agent_turn_profile_removed
        BEFORE DELETE ON agent_profile_draft
        BEGIN UPDATE private_agent_first_turn SET state='cancelled' WHERE profile_ref=OLD.profile_id AND state='pending'; END""")


def current_admin(db, owner, version):
    require_current_owner(db, owner, version)
    if db.execute("SELECT 1 FROM user WHERE id=? AND is_admin=1", (owner,)).fetchone() is None:
        raise PermissionError("manual loopback unavailable")


def existing_turn(db, owner, profile_id):
    row = db.execute("""SELECT s.thread_id FROM private_agent_first_turn s JOIN private_agent_thread t ON t.thread_id=s.thread_id
        WHERE t.owner_id=? AND t.profile_ref=? AND s.profile_ref=t.profile_ref""", (owner, profile_id)).fetchone()
    return row["thread_id"] if row else None


def claim_first_turn(db, owner, version, profile, choice, prompt):
    if not valid_text(prompt, MAX_PROMPT_BYTES):
        raise ValueError("invalid prompt")
    with _owner_write(db, owner, version):
        current_admin(db, owner, version)
        current = get_draft(db, owner, profile["profile_id"])
        if current is None or dict(current) != dict(profile):
            raise LookupError("profile changed")
        found = existing_turn(db, owner, profile["profile_id"])
        if found:
            return found, False
        count = db.execute("SELECT count(*) FROM private_agent_thread WHERE owner_id=?", (owner,)).fetchone()[0]
        if count >= MAX_THREADS:
            raise ValueError("transcript limit")
        thread_id = "agent-" + uuid4().hex
        db.execute("INSERT INTO private_agent_thread(thread_id,owner_id,profile_ref,profile_id) VALUES(?,?,?,?)",
                   (thread_id, owner, profile["profile_id"], profile["profile_id"]))
        db.execute("INSERT INTO private_agent_first_turn(thread_id,profile_ref,model,target,prompt) VALUES(?,?,?,?,?)",
                   (thread_id, profile["profile_id"], choice.model, choice.target, prompt))
        return thread_id, True


def _current_binding(db, owner, thread_id, profile, same_config):
    thread = _thread(db, owner, thread_id)
    current = get_draft(db, owner, profile["profile_id"])
    return (thread["profile_id"] == profile["profile_id"] and current is not None
            and dict(current) == dict(profile) and same_config())


def before_dispatch(db, owner, version, thread_id, profile, same_config):
    with _owner_write(db, owner, version):
        current_admin(db, owner, version)
        if not _current_binding(db, owner, thread_id, profile, same_config):
            db.execute("UPDATE private_agent_first_turn SET state='cancelled' WHERE thread_id=? AND state='pending'", (thread_id,))
            return False
        return db.execute("UPDATE private_agent_first_turn SET dispatch_started=1 WHERE thread_id=? AND state='pending' AND dispatch_started=0",
                          (thread_id,)).rowcount == 1


def finish_first_turn(db, owner, version, thread_id, profile, same_config, answer):
    with _owner_write(db, owner, version):
        current_admin(db, owner, version)
        if not _current_binding(db, owner, thread_id, profile, same_config):
            state, answer = "cancelled", ""
        elif answer is None:
            state, answer = "failed", ""
        else:
            state = "completed"
        db.execute("UPDATE private_agent_first_turn SET state=?,answer=? WHERE thread_id=? AND state='pending' AND dispatch_started=1",
                   (state, answer, thread_id))

"""Persistent optional background jobs for SimpleOffice 3.0."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import time
import uuid
from typing import Callable, Mapping

from .sqlite_utils import connect as sqlite_connect


TERMINAL_STATES={"succeeded","failed","cancelled"}
CLAIMABLE_STATES={"queued","retry_scheduled","running"}


class RetryableJobError(RuntimeError):
    pass


class PermanentJobError(RuntimeError):
    pass


class JobClaimLostError(ValueError):
    """The job is no longer owned by this live claim."""


@dataclass(frozen=True)
class Job:
    job_id: str
    kind: str
    state: str
    idempotency_key: str
    principal: str
    payload: dict
    progress: dict
    priority: int
    attempt: int
    max_attempts: int
    available_at: int
    lease_owner: str
    lease_until: int
    created_at: int
    started_at: int
    finished_at: int
    updated_at: int
    last_error: str
    claim_generation: int = 0
    dispatch_reserved: bool = False


def _json(value: Mapping | None) -> str:
    encoded=json.dumps(dict(value or {}),ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if len(encoded.encode("utf-8")) > 64*1024:
        raise ValueError("job payload is too large")
    return encoded


class JobStore:
    """Small SQLite queue with leases, crash recovery and idempotent enqueue."""

    def __init__(self, root: str | Path):
        self.root=Path(root).expanduser().resolve()
        self.path=self.root/".simpleoffice-meta"/"v3-jobs.sqlite3"
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self._initialize()

    def _db(self):
        db=sqlite_connect(self.path,timeout=30)
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def _initialize(self):
        with self._db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS v3_job(
                job_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                state TEXT NOT NULL,
                idempotency_key TEXT NOT NULL UNIQUE,
                principal TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 0,
                attempt INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3,
                available_at INTEGER NOT NULL,
                lease_owner TEXT NOT NULL DEFAULT '',
                lease_until INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                started_at INTEGER NOT NULL DEFAULT 0,
                finished_at INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL,
                last_error TEXT NOT NULL DEFAULT '',
                progress_json TEXT NOT NULL DEFAULT '{}',
                dispatch_reserved INTEGER NOT NULL DEFAULT 0,
                claim_generation INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS ix_v3_job_claim
              ON v3_job(state,available_at,priority DESC,created_at);
            CREATE INDEX IF NOT EXISTS ix_v3_job_updated
              ON v3_job(updated_at DESC,job_id);
            CREATE INDEX IF NOT EXISTS ix_v3_job_principal_kind_activity
              ON v3_job(principal COLLATE BINARY,kind,updated_at);
            DROP INDEX IF EXISTS ix_v3_job_principal_kind;
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {str(row[1]) for row in db.execute("PRAGMA table_info(v3_job)")}
            if "progress_json" not in columns:
                db.execute("ALTER TABLE v3_job ADD COLUMN progress_json TEXT NOT NULL DEFAULT '{}'")
            if "dispatch_reserved" not in columns:
                db.execute("ALTER TABLE v3_job ADD COLUMN dispatch_reserved INTEGER NOT NULL DEFAULT 0")
            if "claim_generation" not in columns:
                db.execute("ALTER TABLE v3_job ADD COLUMN claim_generation INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _record(row: sqlite3.Row) -> Job:
        return Job(
            str(row["job_id"]),str(row["kind"]),str(row["state"]),str(row["idempotency_key"]),
            str(row["principal"]),json.loads(row["payload_json"] or "{}"),
            json.loads(row["progress_json"] or "{}"),int(row["priority"]),
            int(row["attempt"]),int(row["max_attempts"]),int(row["available_at"]),
            str(row["lease_owner"]),int(row["lease_until"]),int(row["created_at"]),
            int(row["started_at"]),int(row["finished_at"]),int(row["updated_at"]),str(row["last_error"]),
            int(row["claim_generation"]),bool(row["dispatch_reserved"]),
        )

    def enqueue(
        self,
        kind: str,
        payload: Mapping | None,
        principal: str,
        *,
        idempotency_key: str,
        priority: int = 0,
        not_before: int = 0,
        max_attempts: int = 3,
        max_open_per_principal: int = 0,
        max_open_total: int = 0,
        max_created_per_principal_window: int = 0,
        max_created_total_window: int = 0,
        window_seconds: int = 86_400,
    ) -> Job:
        kind=str(kind).strip(); principal=str(principal).strip(); key=str(idempotency_key).strip()
        if not kind or not principal or not key:
            raise ValueError("kind, principal and idempotency key are required")
        if type(not_before) is not int or not 0 <= not_before <= (1 << 63) - 1:
            raise ValueError("invalid earliest job time")
        now=int(time.time()); encoded=_json(payload)
        attempts=max(1,min(40,int(max_attempts))); prio=max(-100,min(100,int(priority)))
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing=db.execute("SELECT * FROM v3_job WHERE idempotency_key=?",(key,)).fetchone()
            if existing:
                # A global key collision must not expose another owner's payload
                # or silently substitute a job of a different kind.
                if existing["principal"] != principal or existing["kind"] != kind:
                    raise ValueError("job idempotency key conflict")
                return self._record(existing)
            if max_open_total:
                db.execute(
                    "DELETE FROM v3_job WHERE kind=? AND state IN ('succeeded','failed','cancelled') AND updated_at<?",
                    (kind,now-30*24*60*60),
                )
                active_total=int(db.execute(
                    "SELECT COUNT(*) FROM v3_job WHERE kind=? AND state IN ('queued','retry_scheduled','running')",
                    (kind,),
                ).fetchone()[0])
                if active_total >= max(1,min(5000,int(max_open_total))):
                    raise ValueError("background job queue is at capacity")
            if max_open_per_principal:
                active_principal=int(db.execute(
                    """SELECT COUNT(*) FROM v3_job
                       WHERE kind=? AND principal=? AND state IN ('queued','retry_scheduled','running')""",
                    (kind,principal),
                ).fetchone()[0])
                if active_principal >= max(1,min(100,int(max_open_per_principal))):
                    raise ValueError("too many active jobs for this user")
            window_start=now-max(60,min(31*24*60*60,int(window_seconds)))
            if max_created_total_window:
                total_recent=int(db.execute(
                    "SELECT COUNT(*) FROM v3_job WHERE kind=? AND created_at>=?",
                    (kind,window_start),
                ).fetchone()[0])
                if total_recent >= max(1,min(100_000,int(max_created_total_window))):
                    raise ValueError("background job rate limit reached")
            if max_created_per_principal_window:
                principal_recent=int(db.execute(
                    "SELECT COUNT(*) FROM v3_job WHERE kind=? AND principal=? AND created_at>=?",
                    (kind,principal,window_start),
                ).fetchone()[0])
                if principal_recent >= max(1,min(10_000,int(max_created_per_principal_window))):
                    raise ValueError("background job rate limit reached for this user")
            job_id=uuid.uuid4().hex
            db.execute(
                """INSERT INTO v3_job(job_id,kind,state,idempotency_key,principal,payload_json,
                   priority,max_attempts,available_at,created_at,updated_at)
                   VALUES(?,?,'queued',?,?,?,?,?,?,?,?)""",
                (job_id,kind,key,principal,encoded,prio,attempts,not_before,now,now),
            )
            row=db.execute("SELECT * FROM v3_job WHERE job_id=?",(job_id,)).fetchone()
        return self._record(row)

    def get(self, job_id: str) -> Job | None:
        with self._db() as db:
            row=db.execute("SELECT * FROM v3_job WHERE job_id=?",(str(job_id),)).fetchone()
        return self._record(row) if row else None

    def update_progress(
        self,
        job_id: str,
        worker: str,
        progress: Mapping | None,
        *,
        lease_seconds: int = 900,
        claim_generation: int | None = None,
    ) -> Job:
        """Update progress; reserved dispatches require a live, matching claim generation.

        Legacy callers for non-reserved jobs retain their existing lease-owner contract.
        A supplied generation always requires a live lease.
        """
        encoded = _json(progress)
        if claim_generation is not None and (type(claim_generation) is not int or not 0 < claim_generation <= (1 << 63) - 1):
            raise ValueError("invalid claim generation")
        generation = claim_generation or 0
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = int(time.time())
            cursor = db.execute(
                """UPDATE v3_job SET progress_json=?,updated_at=?,lease_until=?
                   WHERE job_id=? AND state='running' AND lease_owner=?
                     AND ((dispatch_reserved=0 AND ?=0)
                          OR (claim_generation=? AND claim_generation>0 AND lease_until>?))""",
                (encoded,current,current+max(5,min(3600,int(lease_seconds))),str(job_id),str(worker),
                 generation,generation,current),
            )
            if cursor.rowcount != 1:
                raise ValueError("job progress update requires the active worker lease")
        result = self.get(job_id)
        if result is None:
            raise LookupError("unknown job")
        return result

    def claim(self, worker: str, *, lease_seconds: int=60, now: int | None=None) -> Job | None:
        owner=str(worker).strip()
        if not owner:
            raise ValueError("worker id is required")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current=int(time.time()) if now is None else int(now)
            lease_until=current+max(5,min(3600,int(lease_seconds)))
            # A reserved dispatch may already have reached an external provider.
            # Do not reclaim it, even with the same worker ID.
            db.execute(
                """UPDATE v3_job SET state='failed',lease_owner='',lease_until=0,
                   finished_at=?,updated_at=?,last_error=?
                   WHERE state='running' AND dispatch_reserved=1 AND lease_until<=?""",
                (current,current,"dispatch outcome unknown after worker lease expired",current),
            )
            row=db.execute(
                """SELECT * FROM v3_job
                   WHERE state IN ('queued','retry_scheduled','running')
                     AND available_at<=?
                     AND (state!='running' OR lease_until<=? OR lease_owner=?)
                     AND dispatch_reserved=0
                   ORDER BY priority DESC,created_at,job_id LIMIT 1""",
                (current,current,owner),
            ).fetchone()
            if not row:
                return None
            attempt=int(row["attempt"])+1
            started=int(row["started_at"]) or current
            db.execute(
                """UPDATE v3_job SET state='running',attempt=?,lease_owner=?,lease_until=?,
                   claim_generation=claim_generation+1,
                   started_at=?,updated_at=?,last_error='' WHERE job_id=?""",
                (attempt,owner,lease_until,started,current,row["job_id"]),
            )
            updated=db.execute("SELECT * FROM v3_job WHERE job_id=?",(row["job_id"],)).fetchone()
        return self._record(updated)

    def reserve_first_dispatch(
        self, job: Job, *, now: int | None = None, expires_at: int | None = None,
    ) -> bool:
        """Consume a one-shot dispatch reservation against the current database lease.

        The flag is not reset by progress, failure or reclaim; manual retry
        is rejected after reservation because the external outcome may be unknown.
        Claim generations distinguish retries even with identical lease timestamps.
        An optional exclusive deadline is checked after the database write lock
        is acquired, using the live clock unless a test time is supplied.
        This is not authorization or provider acknowledgment: callers must check
        permissions and must not retry an ambiguous external effect.
        """
        if job.dispatch_reserved or job.state != "running" or type(job.attempt) is not int or job.attempt != 1:
            return False
        if type(job.max_attempts) is not int or job.max_attempts != 1 or not job.lease_owner:
            return False
        if type(job.claim_generation) is not int or job.claim_generation <= 0:
            return False
        if expires_at is not None and (type(expires_at) is not int or not 0 < expires_at <= (1 << 63) - 1):
            return False
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = int(time.time()) if now is None else int(now)
            if expires_at is not None and current >= expires_at:
                return False
            cursor = db.execute(
                """UPDATE v3_job SET dispatch_reserved=1
                   WHERE job_id=? AND kind=? AND principal=? AND idempotency_key=?
                     AND payload_json=? AND state='running' AND attempt=1 AND max_attempts=1
                     AND available_at=? AND available_at<=? AND lease_owner=?
                     AND lease_until=? AND lease_until>? AND started_at=? AND started_at<=?
                     AND claim_generation=? AND dispatch_reserved=0""",
                (job.job_id, job.kind, job.principal, job.idempotency_key, _json(job.payload),
                 job.available_at, current, job.lease_owner, job.lease_until, current, job.started_at, current,
                 job.claim_generation),
            )
            return cursor.rowcount == 1

    def succeed(
        self, job_id: str, *, now: int | None=None, worker: str | None=None,
        claim_generation: int | None=None,
    ) -> Job:
        return self._terminal(job_id,"succeeded","",now,worker=worker,claim_generation=claim_generation)

    def fail(
        self, job_id: str, error: str, *, retryable: bool, now: int | None=None,
        worker: str | None=None, claim_generation: int | None=None,
    ) -> Job:
        message=" ".join(str(error).replace("\x00"," ").split())[:1000]
        return self._terminal(job_id,"failed",message,now,worker=worker,
                              claim_generation=claim_generation,retryable=retryable)

    def _terminal(
        self, job_id: str, state: str, error: str="", now: int | None=None, *,
        worker: str | None=None, claim_generation: int | None=None, retryable: bool=False,
    ) -> Job:
        if state not in TERMINAL_STATES:
            raise ValueError("invalid terminal state")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current=int(time.time()) if now is None else int(now)
            row=db.execute("SELECT * FROM v3_job WHERE job_id=?",(job_id,)).fetchone()
            if not row:
                raise LookupError("unknown job")
            if state=="cancelled":
                # Decide under the same write lock as claim/completion.
                if row["state"]=="running":
                    raise ValueError("running jobs require cooperative cancellation")
                if row["state"] in TERMINAL_STATES:
                    return self._record(row)
            if row["dispatch_reserved"]:
                # Preserve a terminal result already recorded by completion or recovery.
                if row["state"]!="running":
                    return self._record(row)
                if (state=="cancelled" or not worker or worker!=row["lease_owner"]
                        or type(claim_generation) is not int or claim_generation<=0
                        or claim_generation!=row["claim_generation"] or current>=row["lease_until"]):
                    raise JobClaimLostError("job completion requires the active worker lease")
            elif worker is not None or claim_generation is not None:
                # Explicit worker claims must also be fenced before dispatch reservation.
                if (row["state"]!="running" or state=="cancelled" or not worker
                        or worker!=row["lease_owner"] or type(claim_generation) is not int
                        or claim_generation<=0 or claim_generation!=row["claim_generation"]
                        or current>=row["lease_until"]):
                    raise JobClaimLostError("job completion requires the active worker lease")
            if state=="failed" and retryable and not row["dispatch_reserved"] and row["attempt"]<row["max_attempts"]:
                delay=min(3600,max(5,5*(2 ** max(0,row["attempt"]-1))))
                db.execute(
                    """UPDATE v3_job SET state='retry_scheduled',available_at=?,lease_owner='',
                       lease_until=0,last_error=?,updated_at=? WHERE job_id=?""",
                    (current+delay,error,current,job_id),
                )
            else:
                db.execute(
                    """UPDATE v3_job SET state=?,lease_owner='',lease_until=0,finished_at=?,
                       updated_at=?,last_error=? WHERE job_id=?""",
                    (state,current,current,str(error)[:1000],job_id),
                )
            return self._record(db.execute("SELECT * FROM v3_job WHERE job_id=?",(job_id,)).fetchone())

    def cancel(self, job_id: str, *, now: int | None=None) -> Job:
        return self._terminal(job_id,"cancelled","",now)

    def retry_failed(self, job_id: str, *, now: int | None=None) -> Job:
        """Retry only a failed job with no reserved external dispatch."""
        current=int(time.time()) if now is None else int(now)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT * FROM v3_job WHERE job_id=?",(job_id,)).fetchone()
            if row is None:
                raise LookupError("unknown job")
            if row["state"]!="failed":
                raise ValueError("only failed jobs can be retried")
            if row["dispatch_reserved"]:
                raise ValueError("dispatch already reserved; external outcome may be unknown")
            db.execute(
                """UPDATE v3_job SET state='queued',attempt=0,available_at=?,finished_at=0,
                   lease_owner='',lease_until=0,last_error='',updated_at=? WHERE job_id=?""",
                (current,current,job_id),
            )
            return self._record(db.execute("SELECT * FROM v3_job WHERE job_id=?",(job_id,)).fetchone())

    def list(self, *, state: str="", kind: str="", limit: int=100) -> list[Job]:
        size=max(1,min(500,int(limit)))
        with self._db() as db:
            rows=db.execute(
                """SELECT * FROM v3_job
                   WHERE (?='' OR state=?) AND (?='' OR kind=?)
                   ORDER BY updated_at DESC,job_id DESC LIMIT ?""",
                (state,state,kind,kind,size),
            ).fetchall()
        return [self._record(row) for row in rows]

    def recent_for_principal(self, principal: str, kind: str, *, limit: int = 50) -> list[Job]:
        if not principal or not kind:
            return []
        size = max(1, min(100, int(limit)))
        # updated_at has second precision. For ties, order by insertion, not random UUID.
        # SQLite's rowid is used only within this query; the public job ID remains unchanged.
        with self._db() as db:
            rows = db.execute(
                """SELECT * FROM v3_job WHERE principal=? COLLATE BINARY AND kind=?
                   ORDER BY updated_at DESC, rowid DESC LIMIT ?""",
                (principal, kind, size),
            ).fetchall()
        return [self._record(row) for row in rows]

    def metrics(self, *, now: int | None=None) -> dict[str, int]:
        current=int(time.time()) if now is None else int(now)
        with self._db() as db:
            counts={row["state"]:int(row["n"]) for row in db.execute("SELECT state,COUNT(*) n FROM v3_job GROUP BY state")}
            oldest=db.execute("SELECT MIN(created_at) FROM v3_job WHERE state IN ('queued','retry_scheduled')").fetchone()[0]
        return {"queued":counts.get("queued",0)+counts.get("retry_scheduled",0),"running":counts.get("running",0),"failed":counts.get("failed",0),"oldest_age_seconds":max(0,current-int(oldest)) if oldest else 0}


Handler=Callable[[Job],None]


class JobWorker:
    def __init__(
        self,
        store: JobStore,
        handlers: Mapping[str,Handler],
        worker_id: str,
        *,
        lease_seconds: int = 900,
    ):
        self.store=store; self.handlers=dict(handlers); self.worker_id=str(worker_id).strip()
        if not self.worker_id:
            raise ValueError("worker id is required")
        self.lease_seconds=max(5,min(3600,int(lease_seconds)))

    def run_once(self) -> Job | None:
        job=self.store.claim(self.worker_id,lease_seconds=self.lease_seconds)
        if job is None:
            return None
        try:
            return self._run_claimed(job)
        except JobClaimLostError:
            # Do not publish a result for a lost claim. Queue recovery owns
            # any expired reservation and will record the uncertain outcome.
            return self.store.get(job.job_id)

    def _run_claimed(self, job: Job) -> Job:
        claim={"worker":job.lease_owner,"claim_generation":job.claim_generation}
        handler=self.handlers.get(job.kind)
        if handler is None:
            return self.store.fail(job.job_id,f"no handler registered for {job.kind}",retryable=False,**claim)
        try:
            handler(job)
        except RetryableJobError as exc:
            return self.store.fail(job.job_id,str(exc),retryable=True,**claim)
        except PermanentJobError as exc:
            return self.store.fail(job.job_id,str(exc),retryable=False,**claim)
        except Exception:
            return self.store.fail(job.job_id,"job handler failed",retryable=True,**claim)
        return self.store.succeed(job.job_id,**claim)


def document_reindex_handler(root: str | Path) -> Handler:
    """Pilot adapter: run the existing document index reconciliation through the queue."""
    root=Path(root).expanduser().resolve()
    def run(job: Job) -> None:
        from .document_store import DocumentStore
        try:
            DocumentStore(root).scan()
        except (OSError,sqlite3.Error) as exc:
            raise RetryableJobError("document index temporarily unavailable") from exc
        except ValueError as exc:
            raise PermanentJobError("document index rejected the request") from exc
    return run


def default_handlers(
    root: str | Path,
    store: JobStore | None = None,
    worker_id: str = "",
) -> dict[str,Handler]:
    jobs = store or JobStore(root)
    handlers = {"documents.reindex": document_reindex_handler(root)}
    from .v3_copy_notices import NOTICE_JOB_KIND, copy_notice_job_handler

    from .workflow_peer_notice_jobs import KIND as PEER_NOTICE_JOB_KIND, job_handler as peer_notice_job_handler

    from .workflow_local_lamp import KIND as LOCAL_LAMP_JOB_KIND, job_handler as local_lamp_job_handler

    handlers[NOTICE_JOB_KIND] = copy_notice_job_handler(root)
    handlers[LOCAL_LAMP_JOB_KIND] = local_lamp_job_handler(root)
    handlers[PEER_NOTICE_JOB_KIND] = peer_notice_job_handler(root)
    if worker_id:
        from .smart_folder_batch_jobs import batch_handler

        handlers["documents.smart_folder_batch"] = batch_handler(root, jobs, worker_id)
    return handlers

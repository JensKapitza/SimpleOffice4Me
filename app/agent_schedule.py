"""Inert recurring-agent occurrence planning for the existing V3 queue.

This module does not register a scheduler, job handler or provider. The caller
must supply current authorization for an owned profile AND saved request, and
must never enable dispatch until there is durable provider-side attempt control.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
import hashlib
import re
from typing import Callable
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .v3_automation import AutomationRule, AutomationStore
from .v3_automation_timing import utc_instant
from .v3_jobs import Job, JobStore

JOB_KIND = "agents.recurring_request"
AUTHORIZATION = Callable[[int, str, str], bool]
# Initial conservative admission bounds; a provider's actual spend/token
# policy is separate and must be enforced before ANY external request.
GRACE_SECONDS = 300


def _uuid(value: object, *, rule_id: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError("invalid agent schedule reference")
    try:
        identifier = UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError("invalid agent schedule reference") from exc
    if identifier.version != 4 or value != (identifier.hex if rule_id else str(identifier)):
        raise ValueError("invalid agent schedule reference")
    return value


def _owner(principal: str) -> int:
    if not isinstance(principal, str) or not re.fullmatch(r"user:[1-9][0-9]{0,18}", principal):
        raise ValueError("invalid agent schedule owner")
    uid = int(principal[5:])
    if uid > (1 << 63) - 1:
        raise ValueError("invalid agent schedule owner")
    return uid


def _zone(value: object) -> ZoneInfo:
    if not isinstance(value, str) or len(value) > 80:
        raise ValueError("invalid schedule timezone")
    try:
        return ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("invalid schedule timezone") from exc


def _once_instant(value: object) -> datetime:
    """One fixed, minute-aligned UTC instant, with room for its grace window."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:00\+00:00", value):
        raise ValueError("invalid one-time schedule UTC instant")
    try:
        due = utc_instant(value)
        due + timedelta(seconds=GRACE_SECONDS)
    except (ValueError, OverflowError) as exc:
        raise ValueError("invalid one-time schedule UTC instant") from exc
    return due


def _latest_slot(trigger: dict, checked: datetime) -> tuple[datetime | None, int]:
    """Resolve one latest occurrence, never an unbounded catch-up backlog."""
    if type(trigger) is not dict:
        raise ValueError("invalid schedule trigger")
    common = {"type", "name", "recurrence"}
    if trigger.get("type") != "schedule" or trigger.get("name") != JOB_KIND:
        raise ValueError("not an agent recurrence")
    if trigger.get("recurrence") == "once":
        if set(trigger) != common | {"run_at"}:
            raise ValueError("invalid one-time schedule")
        due = _once_instant(trigger["run_at"])
        return (None if checked < due else due), GRACE_SECONDS
    if trigger.get("recurrence") == "interval":
        if set(trigger) != common | {"every_minutes", "anchor_at"}:
            raise ValueError("invalid elapsed recurrence")
        minutes = trigger["every_minutes"]
        if type(minutes) is not int or not 1 <= minutes <= 7 * 24 * 60:
            raise ValueError("invalid elapsed recurrence")
        anchor = utc_instant(trigger["anchor_at"])
        if anchor.second or anchor.microsecond:
            raise ValueError("schedule anchor must be at a minute boundary")
        step = timedelta(minutes=minutes)
        return (None if checked < anchor else anchor + ((checked - anchor) // step) * step,
                min(GRACE_SECONDS, minutes * 60))
    recurrence = trigger.get("recurrence")
    fields = common | {"timezone", "local_time"}
    weekday = None
    if recurrence == "weekly":
        if set(trigger) != fields | {"weekday"}:
            raise ValueError("invalid weekly recurrence")
        weekday = trigger["weekday"]
        if type(weekday) is not int or not 1 <= weekday <= 7:
            raise ValueError("invalid weekly ISO weekday")
    elif recurrence != "daily" or set(trigger) != fields:
        raise ValueError("invalid daily recurrence")
    clock = trigger["local_time"]
    if not isinstance(clock, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
        raise ValueError("invalid recurrence wall time")
    zone = _zone(trigger["timezone"])
    day = checked.astimezone(zone).date()
    # Include yesterday for a grace window crossing local midnight, but no
    # historical catch-up scan. A nonexistent spring-forward wall time is
    # skipped; a repeated hour occurs once at the later instant.
    for offset in (0, 1):
        local_day = day - timedelta(days=offset)
        if weekday is not None and local_day.isoweekday() != weekday:
            continue
        naive = datetime.combine(local_day, time.fromisoformat(clock))
        candidates = {candidate.astimezone(timezone.utc)
                      for candidate in (naive.replace(tzinfo=zone, fold=0), naive.replace(tzinfo=zone, fold=1))
                      if candidate.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) == naive}
        if candidates and max(candidates) <= checked:
            return max(candidates), GRACE_SECONDS
    return None, GRACE_SECONDS


@dataclass(frozen=True)
class Occurrence:
    principal: str
    rule_id: str
    rule_version: int
    profile_id: str
    prompt_ref: str
    due: datetime
    expires: datetime

    @property
    def key(self) -> str:
        # Exclude mutable rule version: editing or re-enabling a rule cannot
        # create a second occurrence for the same owner, rule and UTC slot.
        identity = f"{self.principal}\0{self.rule_id}\0{self.due.isoformat()}"
        return JOB_KIND + ":" + hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def queue_arguments(self) -> dict:
        """Candidate args for an explicit, future JobStore.enqueue call."""
        return {"kind": JOB_KIND, "principal": self.principal, "idempotency_key": self.key,
                "payload": {"rule_id": self.rule_id, "rule_version": self.rule_version,
                            "profile_id": self.profile_id, "prompt_ref": self.prompt_ref,
                            "due": self.due.isoformat(), "expires": self.expires.isoformat()},
                "not_before": int(self.due.timestamp()), "max_attempts": 1,
                "max_open_per_principal": 1, "max_open_total": 100,
                "max_created_per_principal_window": 24, "max_created_total_window": 1000,
                "window_seconds": 86400}


def plan_occurrence(rule: AutomationRule, now: datetime, *, authorized: AUTHORIZATION | None = None) -> Occurrence | None:
    """Plan the current due slot; unavailable authorization is always denied.

    The authenticated owner must be mapped from its stable account ID, never
    from a request's username. Call under the existing rule lock after reading
    the latest revision. This foundation does not enqueue or execute anything.
    """
    candidate = _candidate_occurrence(rule, utc_instant(now))
    return candidate if candidate is not None and _authorized_occurrence(candidate, authorized) else None


def _candidate_occurrence(rule: AutomationRule, checked: datetime) -> Occurrence | None:
    """Validate the rule and resolve a slot without accessing private request data."""
    if not rule.enabled or rule.scope != {"agent_state": "active"}:
        return None
    _owner(rule.owner)
    rule_id = _uuid(rule.rule_id, rule_id=True)
    if type(rule.version) is not int or rule.version < 1:
        raise ValueError("invalid agent schedule revision")
    if rule.conditions or len(rule.actions) != 1:
        raise ValueError("agent recurrence requires one private request")
    action = rule.actions[0]
    if set(action) != {"type", "payload"} or action["type"] != JOB_KIND:
        raise ValueError("invalid agent recurrence action")
    payload = action["payload"]
    if type(payload) is not dict or set(payload) != {"profile_id", "prompt_ref"}:
        raise ValueError("invalid private request reference")
    profile_id, prompt_ref = _uuid(payload["profile_id"]), _uuid(payload["prompt_ref"])
    due, grace = _latest_slot(rule.trigger, checked)
    # Even during the grace period, a newly saved/resumed revision cannot
    # retroactively run a slot that preceded that explicit user action.
    if due is None or due < utc_instant(rule.updated_at) or not due <= checked < due + timedelta(seconds=grace):
        return None
    return Occurrence(rule.owner, rule_id, rule.version, profile_id, prompt_ref, due, due + timedelta(seconds=grace))


def _authorized_occurrence(plan: Occurrence, authorized: AUTHORIZATION | None) -> bool:
    if authorized is None:
        return False
    try:
        return authorized(_owner(plan.principal), plan.profile_id, plan.prompt_ref) is True
    except Exception:
        return False


def matches_current_job(rule: AutomationRule, job: Job, now: datetime, *, authorized: AUTHORIZATION | None = None) -> bool:
    """Preflight only: deny stale/revoked/late/reclaimed or unleased jobs.

    A passing check is NOT permission to dispatch a paid request. The current
    generic worker can reclaim a running lease or manually retry a failed job;
    durable attempt/idempotency control is still needed before provider wiring.
    """
    if (job.dispatch_reserved or job.kind != JOB_KIND or job.state != "running"
            or type(job.attempt) is not int or job.attempt != 1):
        return False
    if type(job.claim_generation) is not int or job.claim_generation <= 0:
        return False
    try:
        checked = utc_instant(now)
        if not job.lease_owner or not job.started_at <= checked.timestamp() < job.lease_until:
            return False
        plan = _candidate_occurrence(rule, checked)
    except (ValueError, OverflowError):
        return False
    if plan is None:
        return False
    args = plan.queue_arguments()
    if (job.principal != plan.principal or job.idempotency_key != plan.key
            or type(job.payload) is not dict or type(job.payload.get("rule_version")) is not int
            or job.payload != args["payload"] or job.available_at != args["not_before"]
            or job.max_attempts != 1):
        return False
    return _authorized_occurrence(plan, authorized)

def reserve_current_dispatch(
    rules: AutomationStore, queue: JobStore, job: Job, *, authorized: AUTHORIZATION | None = None,
) -> bool:
    """Re-read the owned rule under its lock and reserve a still-valid slot.

    Inert integration primitive: no provider is contacted. The authorizer must
    be a current, read-only permission check. Provider budget, revocation at
    actual send, and ambiguous outcome handling remain mandatory before wiring.
    """
    if job.dispatch_reserved or job.kind != JOB_KIND or job.state != "running" or type(job.payload) is not dict:
        return False
    # Both stores must belong to the same application data directory.
    if rules.path.parent != queue.path.parent:
        return False
    try:
        _owner(job.principal)
        rule_id = _uuid(job.payload.get("rule_id"), rule_id=True)
        with rules.rule_lock(rule_id):
            # Do not resolve private references for a missing or stale claim.
            # The later atomic UPDATE still fences concurrent queue changes.
            if queue.get(job.job_id) != job:
                return False
            rule = rules.get(rule_id, job.principal)
            if not matches_current_job(rule, job, datetime.now(timezone.utc), authorized=authorized):
                return False
            # Recheck the deadline with the live clock after the queue lock,
            # not the possibly stale preflight timestamp.
            expires_at = int(utc_instant(job.payload["expires"]).timestamp())
            return queue.reserve_first_dispatch(job, expires_at=expires_at)
    except (LookupError, ValueError, OverflowError):
        return False

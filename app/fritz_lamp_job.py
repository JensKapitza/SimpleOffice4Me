"""Local copy-lamp queue contract: only trusted events and explicit local grants."""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from .v3_automation_timing import received_window_status, timing_envelope, utc_instant

KIND = "automation.local_copy_lamp"
SOURCES = {
    "document.copy_completed": "browser.document_copy",
    "document.copy_job_completed": "replication.batch",
}


class CopyEvent(Protocol):
    event_id: str
    event_type: str
    source: str
    actor: str
    occurred_at: str


@dataclass(frozen=True)
class LampGrant:
    revision: str
    active_since: str
    trigger: str
    active: bool
    timeout_seconds: int
    origin_timezone: str
    required_off_countdown: int | None = None

    def window(self, event: CopyEvent) -> dict | None:
        if self.trigger != event.event_type or type(self.active) is not bool:
            return None
        if not valid_countdown_requirement(self.required_off_countdown, self.active):
            return None
        if type(self.timeout_seconds) is not int or not 10 <= self.timeout_seconds <= 600:
            return None
        if utc_instant(event.occurred_at) < utc_instant(self.active_since):
            return None
        return timing_envelope({"within_seconds": self.timeout_seconds, "timezone": self.origin_timezone},
                               event.occurred_at)


def valid_countdown_requirement(value: object, active: object) -> bool:
    return value is None or (active is True and type(value) is int and 1 <= value <= 1440)


def _valid_event(event: CopyEvent, principal: str) -> bool:
    return (
        bool(principal and event.event_id and event.actor and event.event_type in SOURCES)
        and SOURCES.get(event.event_type) == event.source
        and (event.source != "browser.document_copy" or event.actor == principal)
    )


def enqueue_copy_lamp(queue, event: CopyEvent, principal: str, account: tuple[int, int],
                      grant: LampGrant, now: datetime) -> bool:
    """Persist only references; no network, target or credentials in queue payloads."""
    if not _valid_event(event, principal) or not grant.revision:
        return False
    window = grant.window(event)
    if window is None or received_window_status(window, now) != "ready":
        return False
    key = hashlib.sha256(f"{KIND}\0{account[0]}\0{event.event_id}".encode()).hexdigest()
    queue.enqueue(
        KIND, {"event_id": event.event_id, "actor": event.actor, "account": list(account),
               "revision": grant.revision, "window": window, "active": grant.active,
               "required_off_countdown": grant.required_off_countdown},
        principal, idempotency_key=key, max_attempts=1, max_open_per_principal=20,
        max_open_total=100, max_created_per_principal_window=60, window_seconds=3600,
    )
    return True


def eligibility(event: CopyEvent | None, principal: str, data: dict, account: tuple[int, int] | None,
                grant: LampGrant | None, now: datetime) -> str:
    """Recompute the same original window under current account and grant."""
    if account is None or list(account) != data.get("account") or grant is None:
        return "denied"
    if (event is None or not _valid_event(event, principal) or event.event_id != data.get("event_id")
            or event.actor != data.get("actor") or not grant.revision or grant.revision != data.get("revision")):
        return "denied"
    if "active" in data and (type(data["active"]) is not bool or data["active"] != grant.active):
        return "denied"
    if "required_off_countdown" in data:
        expected = data["required_off_countdown"]
        if not valid_countdown_requirement(expected, data.get("active")) or expected != grant.required_off_countdown:
            return "denied"
    actual = grant.window(event)
    if actual is None or actual != data.get("window"):
        return "denied"
    return received_window_status(actual, now)

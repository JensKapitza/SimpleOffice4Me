"""Review and acknowledge a manual correction to a linked local Android appointment."""
import time

from .android_sync_baseline import import_origin, plan_from_origin
from .android_sync_preview import _calendar_office
from .android_sync_reconcile import Decision
from .android_sync_review import StaleReview, confirm_review, issue_review
from .android_sync_targets import calendar_import_state, source_key, strict_store
from .calendar_collections import CalendarCollections
from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock

_PURPOSE = "android-local-calendar-export-v1"
_SUPPORTED_FIELDS = {"title", "location", "start", "end"}


def _plan(collections, actor, principal, secret, batch, data):
    if batch.source != "calendar" or len(batch.rows) != 1:
        raise ValueError("Confirm one selected Android appointment")
    device = batch.rows[0]
    identity = source_key(batch, principal, device["id"])
    _, linked, revision = calendar_import_state(collections.root, actor, principal, batch, data=data)
    existing = linked.get(identity)
    if existing is None or existing.get("visibility") != "private":
        raise StaleReview("The selected Android appointment has no private owned link")
    if any(existing.get(field) for field in ("organizer", "participants", "raw_ics", "alarms", "conferences")):
        raise StaleReview("Use the SimpleOffice editor for this appointment")
    office = _calendar_office(device["id"], existing)
    diff = plan_from_origin(secret, principal, batch.source, identity, existing.get("source"), device, office)
    if diff.decision is not Decision.EXPORT or not diff.to_android or not all(
            field in _SUPPORTED_FIELDS for field, _ in diff.to_android):
        raise StaleReview("Only standalone text and time changes in the existing timezone are supported")
    return device, identity, existing, dict(diff.to_android), revision


def review_calendar_export(root, actor, principal, session, secret, batch):
    collections = CalendarCollections(root)
    data = strict_store(collections.events.path, "events")
    _, _, _, changes, revision = _plan(collections, actor, principal, secret, batch, data)
    token = issue_review(secret, batch, actor=principal, session=session, target_revision=revision,
                         now=int(time.time()), purpose=_PURPOSE)
    return token, changes


def authorize_calendar_export(root, actor, principal, session, secret, batch, token):
    collections = CalendarCollections(root)
    data = strict_store(collections.events.path, "events")
    _, _, _, changes, revision = _plan(collections, actor, principal, secret, batch, data)
    confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                   now=int(time.time()), purpose=_PURPOSE)
    return changes


def acknowledge_calendar_export(root, actor, principal, session, secret, batch, token, observed):
    """Advance the common field baseline, without changing user fields or publishing DAV."""
    collections = CalendarCollections(root)
    store = collections.events
    with exclusive_file_lock(collections.lock):
        data = strict_store(store.path, "events")
        device, identity, existing, changes, revision = _plan(collections, actor, principal, secret, batch, data)
        confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                       now=int(time.time()), purpose=_PURPOSE)
        if observed != {**device, **changes}:
            raise StaleReview("Android read-back did not match the confirmed edit")
        source = import_origin(secret, principal, batch.source, identity, observed)
        updated = {**existing, "source": {**existing["source"], **source}}
        data["events"] = [updated if row is existing else row for row in data["events"]]
        atomic_json_write(store.path, data)
        store.history.record("calendar_android_export_confirmed", actor, "calendar", updated["event_id"], updated)

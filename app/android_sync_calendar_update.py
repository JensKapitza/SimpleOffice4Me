"""Apply one confirmed Android-side edit to its exact owned single appointment."""
import time
import uuid

from .android_sync_baseline import import_origin, plan_from_origin
from .android_sync_preview import _calendar_office
from .android_sync_reconcile import Decision
from .android_sync_review import StaleReview, confirm_review, issue_review
from .android_sync_targets import calendar_import_state, source_key, strict_store
from .calendar_collections import ANDROID_DAV_PENDING, CalendarCollections
from .document_store import atomic_json_write, utc_now
from .file_lock import exclusive_file_lock

_PURPOSE = "android-calendar-update-v1"
_DIRECT_FIELDS = {"title", "start", "end", "timezone", "location"}
_MIXED_IMPORT_FIELDS = {"title", "location"}
_MIXED_EXPORT_FIELDS = {"title", "location", "start", "end"}


def _calendar_edit_fields(diff, device, office):
    if diff.decision is Decision.IMPORT:
        changed = {field: value for field, value in diff.to_office if field in _DIRECT_FIELDS}
        if "start" in changed and len(device["start"]) == 10:
            changed["timezone"] = "UTC"
        return changed, {**device, "timezone": "UTC"} if device["all_day"] else device
    # In a mixed edit, start with safe text changes from Android. Keep the
    # Office-side fields untouched so the next review can export them.
    if (diff.decision is Decision.MERGE and diff.to_office and diff.to_android
            and all(field in _MIXED_IMPORT_FIELDS for field, _ in diff.to_office)
            and all(field in _MIXED_EXPORT_FIELDS for field, _ in diff.to_android)
            and device["all_day"] is False and office["all_day"] is False
            and device["timezone"] == office["timezone"]):
        changed = dict(diff.to_office)
        return changed, {**office, **changed}
    raise StaleReview("No supported conflict-free Android edit")


def _plan(collections, actor, principal, secret, batch, data):
    if batch.source != "calendar" or len(batch.rows) != 1:
        raise ValueError("Confirm one selected Android appointment")
    device = batch.rows[0]
    identity = source_key(batch, principal, device["id"])
    _, linked, revision = calendar_import_state(collections.root, actor, principal, batch, data=data)
    existing = linked.get(identity)
    if existing is None or existing.get("visibility") != "private":
        raise StaleReview("The selected Android appointment has no active private owned link")
    if any(existing.get(field) for field in ("organizer", "participants", "raw_ics", "alarms", "conferences")):
        raise StaleReview("Use the SimpleOffice editor for this appointment")
    event_id = str(uuid.UUID(existing["event_id"]))
    if event_id != existing["event_id"]:
        raise StaleReview("Invalid linked event")
    resource = f"{event_id}.ics"
    if collections._resource_name(existing) != resource:
        raise StaleReview("Use the SimpleOffice editor for an externally named resource")
    office = _calendar_office(device["id"], existing)
    diff = plan_from_origin(secret, principal, batch.source, identity, existing.get("source"), device, office)
    changed, expected = _calendar_edit_fields(diff, device, office)
    proposed = {**existing, **changed}
    if _calendar_office(device["id"], proposed) != expected:
        raise StaleReview("The event edit does not preserve the reviewed values")
    return device, identity, existing, resource, revision, diff.to_office, changed


def review_calendar_update(root, actor, principal, session, secret, batch):
    collections = CalendarCollections(root)
    data = strict_store(collections.events.path, "events")
    _, _, _, _, revision, changes, _ = _plan(collections, actor, principal, secret, batch, data)
    token = issue_review(secret, batch, actor=principal, session=session, target_revision=revision,
                         now=int(time.time()), purpose=_PURPOSE)
    return token, [field for field, _ in changes]


def apply_calendar_update(root, actor, principal, session, secret, batch, token):
    collections = CalendarCollections(root)
    store = collections.events
    with exclusive_file_lock(collections.lock):
        data = strict_store(store.path, "events")
        collections.flush_android_import_sync_locked(data)
        device, identity, existing, resource, revision, changes, fields = _plan(
            collections, actor, principal, secret, batch, data)
        confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                       now=int(time.time()), purpose=_PURPOSE)
        moment = utc_now()
        history = list(existing.get("changes", []))
        history.extend({"field": field, "old": existing.get(field, ""), "new": value, "at": moment, "actor": actor}
                       for field, value in fields.items() if existing.get(field, "") != value)
        origin = {**existing["source"], **import_origin(secret, principal, batch.source, identity, device)}
        updated = {**existing, **fields, "source": origin, "changes": history[-200:],
                   "updated_at": moment, "updated_by": actor, "sequence": int(existing.get("sequence", 0)) + 1}
        data["events"] = [updated if row is existing else row for row in data["events"]]
        data[ANDROID_DAV_PENDING] = {"calendar_id": batch.office_scope, "owner": actor,
                                     "batch": uuid.uuid4().hex, "resources": [resource]}
        atomic_json_write(store.path, data)
        store.history.record("calendar_event_updated", actor, "calendar", updated["event_id"], updated)
        collections.flush_android_import_sync_locked(data)
    return [field for field, _ in changes]

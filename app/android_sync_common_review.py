"""Re-establish a lost acknowledgement only when both current linked records agree."""
import time

from .android_sync_baseline import import_origin, plan_from_origin
from .android_sync_preview import _calendar_office, _contact_office
from .android_sync_reconcile import Decision
from .android_sync_review import StaleReview, confirm_review, issue_review
from .android_sync_targets import calendar_import_state, contact_import_state, source_key, strict_store
from .calendar_collections import CalendarCollections
from .contact_store import ContactStore
from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock

_PURPOSE = "android-confirm-common-v1"


def _destination(root, batch):
    if batch.source == "contacts":
        return ContactStore(root)
    if batch.source == "calendar":
        return CalendarCollections(root)
    raise ValueError("Invalid source")


def _equal_state(destination, actor, principal, secret, batch):
    if len(batch.rows) != 1:
        raise ValueError("Choose exactly one linked record")
    device = batch.rows[0]
    identity = source_key(batch, principal, device["id"])
    if batch.source == "contacts":
        _, payload, linked, revision = contact_import_state(destination, actor, principal, batch)
        state, existing = linked.get(identity, ("unlinked", None))
        if state != "active":
            raise StaleReview("The selected Android contact is not active and owned")
        office = _contact_office(device["id"], existing)
    else:
        payload = strict_store(destination.events.path, "events")
        _, linked, revision = calendar_import_state(destination.root, actor, principal, batch, data=payload)
        existing = linked.get(identity)
        if existing is None or existing.get("visibility") != "private":
            raise StaleReview("The selected Android appointment is not active and private")
        office = _calendar_office(device["id"], existing)
    source = existing.get("source")
    diff = plan_from_origin(secret, principal, batch.source, identity, source, device, office)
    common = import_origin(secret, principal, batch.source, identity, device)
    if diff.decision is not Decision.IN_SYNC or common["baseline_v1"] == source.get("baseline_v1"):
        raise StaleReview("No identical unconfirmed comparison remains")
    return payload, existing, common, revision


def review_common(root, actor, principal, session, secret, batch):
    _, _, _, revision = _equal_state(_destination(root, batch), actor, principal, secret, batch)
    return issue_review(secret, batch, actor=principal, session=session, target_revision=revision,
                        now=int(time.time()), purpose=_PURPOSE)


def apply_common(root, actor, principal, session, secret, batch, token):
    destination = _destination(root, batch)
    if batch.source == "contacts":
        lock, store, path, rows, record = (destination.control / ".contacts-write.lock", destination,
                                           destination.contacts_path, "contacts", "contact_id")
    else:
        lock, store, path, rows, record = (destination.lock, destination.events,
                                           destination.events.path, "events", "event_id")
    with exclusive_file_lock(lock):
        payload, existing, common, revision = _equal_state(destination, actor, principal, secret, batch)
        confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                       now=int(time.time()), purpose=_PURPOSE)
        updated = {**existing, "source": {**existing["source"], **common}}
        payload[rows] = [updated if row is existing else row for row in payload[rows]]
        atomic_json_write(path, payload)
        store.history.record("android_common_state_confirmed", actor, rows, updated[record], updated)

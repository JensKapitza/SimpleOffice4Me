"""Non-destructive first import of reviewed Android events into an owned calendar."""
import time
import uuid

from .android_sync_baseline import import_origin
from .android_sync_review import confirm_review
from .android_sync_targets import PROVIDER, inspect_target, source_key, strict_store
from .calendar_collections import ANDROID_DAV_PENDING, CalendarCollections
from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock
from .recurrence import validate_recurrence


def apply_new_calendar_events(root, actor, principal, session_digest, secret, batch, token):
    """Review is revalidated under the ordinary calendar write lock.

    This phase only creates new events. An existing linked event, including a
    tombstone or a local edit, is never silently replaced or brought back.
    """
    if batch.source != "calendar":
        raise ValueError("Unsupported import type")
    collections = CalendarCollections(root)
    store = collections.events
    with exclusive_file_lock(collections.lock):
        data = strict_store(store.path, "events")
        collections.flush_android_import_sync_locked(data)
        _, _, revision = inspect_target(root, actor, principal, batch)
        confirm_review(secret, batch, token, actor=principal, session=session_digest,
                       target_revision=revision, now=int(time.time()))
        known = {
            row["source"].get("source_id") for row in data["events"]
            if row.get("owner") == actor and isinstance(row.get("source"), dict)
            and row["source"].get("provider") == PROVIDER and isinstance(row["source"].get("source_id"), str)
        }
        created = []
        for candidate in batch.rows:
            identity = source_key(batch, principal, candidate["id"])
            if identity in known:
                continue
            row = store._event("", candidate["title"], "Vom Android-Gerät importiert",
                               candidate["start"], candidate["end"], "", actor, "private", "", [],
                               metadata={"location": candidate["location"]})
            series = candidate.get("series")
            if series:
                row["recurrence"] = validate_recurrence({**series, "timezone": "UTC"}, candidate["start"])
                source = {"provider": PROVIDER, "source_id": identity}
            else:
                source = import_origin(secret, principal, batch.source, identity, candidate)
            row.update(owner=actor, calendar_id=batch.office_scope, timezone=candidate["timezone"],
                       source=source, status="active")
            created.append(row)
        if created:
            data["events"].extend(created)
            data[ANDROID_DAV_PENDING] = {"calendar_id": batch.office_scope, "owner": actor,
                                         "batch": uuid.uuid4().hex,
                                         "resources": [f'{row["event_id"]}.ics' for row in created]}
            atomic_json_write(store.path, data)
            for row in created:
                store.history.record("calendar_event_created", actor, "calendar", row["event_id"], row)
            collections.flush_android_import_sync_locked(data)
    return len(created)

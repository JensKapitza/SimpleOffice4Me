"""Multiple calendar collections, scoped DAV credentials and sync journals."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pathlib import Path
from typing import Any

from .caldav_credentials import CalDAVCredentials
from .calendar_store import CalendarStore
from .document_store import CONTROL_DIR, atomic_json_write, utc_now
from .file_lock import exclusive_file_lock
from .revision_history import RevisionHistory


CALENDAR_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
ANDROID_DAV_PENDING = "android_dav_pending"
_ANDROID_BATCH = re.compile(r"[0-9a-f]{32}")
_ANDROID_RESOURCE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.ics")


class CalendarConflict(ValueError):
    def __init__(self, event: dict[str, Any] | None = None):
        super().__init__("calendar resource changed concurrently")
        self.event = event


class CalendarCollections:
    """Additive collection metadata; legacy events remain in ``default``."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.control = self.root / CONTROL_DIR
        self.path = self.control / "calendar-collections.json"
        self.auth_path = self.control / "caldav-auth.json"
        self.lock = self.control / ".calendar-write.lock"
        self.events = CalendarStore(self.root)
        self.history = RevisionHistory(self.root)

    @staticmethod
    def default(owner: str) -> dict[str, Any]:
        return {"calendar_id": "default", "name": "Persönlich", "description": "Persönlicher Standardkalender", "color": "#2563eb", "timezone": "Europe/Berlin", "owner": owner, "access": {}, "sync_revision": 0, "sync_log": [], "created_at": "", "updated_at": ""}

    def calendars(self, actor: str) -> list[dict[str, Any]]:
        data = self._read()
        result = [item for item in data["calendars"] if self.can_read(item, actor)]
        if not any(item.get("calendar_id") == "default" and item.get("owner") == actor for item in result):
            result.append(self.default(actor))
        return sorted(result, key=lambda item: (item.get("owner") != actor, item.get("name", "").casefold()))

    def get(self, calendar_id: str, actor: str, write: bool = False) -> dict[str, Any]:
        item = next((c for c in self.calendars(actor) if c.get("calendar_id") == calendar_id), None)
        if item is None or (write and not self.can_write(item, actor)):
            raise ValueError("calendar not found or not permitted")
        return item

    def update(self, calendar_id: str, actor: str, name: str = "", color: str = "", timezone: str = "", description: str | None = None) -> dict[str, Any]:
        """Update owner-controlled collection metadata without changing access."""
        with exclusive_file_lock(self.lock):
            data = self._read(); item = self._stored(data, calendar_id, actor)
            if item.get("owner") != actor:
                raise ValueError("only the calendar owner may update it")
            if name.strip(): item["name"] = name.strip()[:120]
            if color:
                if not re.fullmatch(r"#[0-9a-fA-F]{6}", color): raise ValueError("invalid calendar color")
                item["color"] = color.lower()
            if timezone:
                try: ZoneInfo(timezone)
                except ZoneInfoNotFoundError as exc: raise ValueError("calendar timezone must be a known IANA timezone") from exc
                item["timezone"] = timezone
            if description is not None: item["description"] = description.strip()[:500]
            item["updated_at"] = utc_now(); atomic_json_write(self.path, data)
        self.history.record("calendar_collection_updated", actor, "calendar-collections", calendar_id, item)
        return item

    def create(self, name: str, actor: str, color: str = "#2563eb", timezone: str = "Europe/Berlin", description: str = "", calendar_id: str = "") -> dict[str, Any]:
        if not actor.strip() or not name.strip():
            raise ValueError("calendar name and user are required")
        calendar_id = calendar_id.strip().lower() or str(uuid.uuid4())
        if not CALENDAR_ID.fullmatch(calendar_id) or calendar_id == "default":
            raise ValueError("invalid calendar id")
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise ValueError("calendar color must be a six-digit hex color")
        try:
            ZoneInfo(timezone.strip() or "UTC")
        except ZoneInfoNotFoundError as exc:
            raise ValueError("calendar timezone must be a known IANA timezone") from exc
        now = utc_now()
        item = {"calendar_id": calendar_id, "name": name.strip()[:120], "description": description.strip()[:500], "color": color.lower(), "timezone": timezone.strip()[:80] or "UTC", "owner": actor, "access": {}, "sync_revision": 0, "sync_log": [], "created_at": now, "updated_at": now}
        with exclusive_file_lock(self.lock):
            data = self._read()
            if any(c.get("calendar_id") == calendar_id for c in data["calendars"]):
                raise ValueError("calendar id already exists")
            data["calendars"].append(item)
            atomic_json_write(self.path, data)
        self.history.record("calendar_collection_created", actor, "calendar-collections", calendar_id, item)
        return item

    def update_sharing(self, calendar_id: str, access: dict[str, str], actor: str) -> dict[str, Any]:
        with exclusive_file_lock(self.lock):
            data = self._read()
            item = self._stored(data, calendar_id, actor)
            if item.get("owner") != actor:
                raise ValueError("only the calendar owner may change sharing")
            item["access"] = {user.strip(): role for user, role in access.items() if user.strip() and user.strip() != actor and role in {"read", "edit"}}
            item["updated_at"] = utc_now()
            atomic_json_write(self.path, data)
        self.history.record("calendar_collection_sharing_updated", actor, "calendar-collections", calendar_id, item)
        return item

    def delete(self, calendar_id: str, actor: str) -> None:
        if calendar_id == "default":
            raise ValueError("the default calendar cannot be deleted")
        with exclusive_file_lock(self.lock):
            data = self._read(); item = self._stored(data, calendar_id, actor)
            if item.get("owner") != actor:
                raise ValueError("only the calendar owner may delete it")
            if any((e.get("calendar_id") or "default") == calendar_id and e.get("status") != "deleted" for e in self.events.events()):
                raise ValueError("calendar must be empty before deletion")
            data["calendars"] = [c for c in data["calendars"] if c.get("calendar_id") != calendar_id]
            atomic_json_write(self.path, data)
        self.history.record("calendar_collection_deleted", actor, "calendar-collections", calendar_id, {**item, "deleted_at": utc_now()})

    def activate(self, username: str, password: str, actor: str) -> None:
        created_at = CalDAVCredentials(self.auth_path, self.lock).activate(username, password, actor)
        self.history.record("caldav_activated", actor, "calendar-collections", f"caldav-{username}", {"username": username, "enabled": True, "created_at": created_at})

    def authenticate(self, username: str, password: str) -> bool:
        return CalDAVCredentials(self.auth_path, self.lock).authenticate(username, password)

    def resource_events(self, calendar_id: str, actor: str, include_deleted: bool = False) -> list[dict[str, Any]]:
        calendar = self.get(calendar_id, actor)
        items = [e for e in self.events.events() if (e.get("calendar_id") or "default") == calendar_id and (e.get("owner") == calendar.get("owner") or calendar_id != "default")]
        return items if include_deleted else [e for e in items if e.get("status") != "deleted"]

    @staticmethod
    def _events_in_collection(data, calendar_id, owner):
        return [event for event in data.get("events", [])
                if (event.get("calendar_id") or "default") == calendar_id
                and (calendar_id != "default" or event.get("owner") == owner)]

    @staticmethod
    def _resource_name(event):
        return event.get("caldav_resource") or f'{event["event_id"]}.ics'

    def put_event(self, calendar_id: str, resource: str, values: dict[str, Any], actor: str, expected_etag: str | None = None, create_only: bool = False) -> tuple[dict[str, Any], bool]:
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,160}\.ics", resource):
            raise ValueError("invalid calendar resource name")
        with exclusive_file_lock(self.lock):
            calendar = self.get(calendar_id, actor, write=True)
            data = self.events._read()
            candidates = self._events_in_collection(data, calendar_id, calendar["owner"])
            existing = next((e for e in candidates if self._resource_name(e) == resource), None)
            if create_only and existing is not None:
                raise CalendarConflict(existing)
            if expected_etag is not None and (existing is None or self.etag(existing) != expected_etag):
                raise CalendarConflict(existing)
            uid = values["uid"]
            duplicate = next((e for e in candidates if e is not existing
                              and (e.get("source_uid") or e["event_id"] + "@simpleoffice.local") == uid
                              and e.get("status") != "deleted"), None)
            if duplicate:
                raise ValueError("UID already exists in this calendar collection")
            event = self.events._event(existing.get("event_id", "") if existing else "", values["title"], values.get("description") or "CalDAV-Termin", values["start"], values.get("end", ""), "", actor, existing.get("visibility", "private") if existing else "private", existing.get("public_notice", "") if existing else "", values.get("tags", []), existing, values)
            event.update({"owner": calendar["owner"], "calendar_id": calendar_id, "caldav_resource": resource, "source_uid": uid, "source": (existing or {}).get("source") or "caldav", "status": values.get("status", "active"), "sequence": int(values.get("sequence", 0)), "organizer": values.get("organizer", {}), "participants": values.get("participants", []), "timezone": values.get("timezone", ""), "recurrence": values.get("recurrence", {}), "recurrence_overrides": values.get("recurrence_overrides", []), "alarms": values.get("alarms", []), "raw_ics": values.get("raw_ics", "")})
            data["events"] = [e for e in data.get("events", []) if e.get("event_id") != event["event_id"]] + [event]
            atomic_json_write(self.events.path, data)
            self._bump(calendar_id, calendar["owner"], resource, False)
        self.history.record("calendar_event_caldav_created" if existing is None else "calendar_event_caldav_updated", actor, "calendar", event["event_id"], event)
        return event, existing is None

    def delete_event(self, calendar_id: str, resource: str, actor: str, expected_etag: str | None = None) -> dict[str, Any]:
        with exclusive_file_lock(self.lock):
            calendar = self.get(calendar_id, actor, write=True)
            data = self.events._read()
            candidates = self._events_in_collection(data, calendar_id, calendar["owner"])
            event = next((e for e in candidates if self._resource_name(e) == resource
                          and e.get("status") != "deleted"), None)
            if event is None:
                raise ValueError("calendar resource not found")
            if expected_etag is not None and self.etag(event) != expected_etag:
                raise CalendarConflict(event)
            changed_at = utc_now()
            previous_status = event.get("status", "active")
            event.update({"status": "deleted", "status_changed_at": changed_at, "status_changed_by": actor, "updated_at": changed_at, "updated_by": actor, "sequence": int(event.get("sequence", 0)) + 1})
            event.setdefault("status_history", []).append({"from": previous_status, "to": "deleted", "by": actor, "at": changed_at, "moved_to": ""})
            atomic_json_write(self.events.path, data); self._bump(calendar_id, calendar["owner"], resource, True)
        self.history.record("calendar_event_caldav_deleted", actor, "calendar", event["event_id"], event)
        return event

    def record_event_move(self, event: dict[str, Any], source_calendar_id: str, actor: str) -> None:
        """Publish a web-originated collection move to both DAV sync journals."""
        target_id = event.get("calendar_id") or "default"
        source = self.get(source_calendar_id, actor, write=True); target = self.get(target_id, actor, write=True)
        resource = event.get("caldav_resource") or f'{event["event_id"]}.ics'
        with exclusive_file_lock(self.lock):
            if source_calendar_id != target_id:
                self._bump(source_calendar_id, source["owner"], resource, True)
            self._bump(target_id, target["owner"], resource, False)
        action = "calendar_event_collection_moved" if source_calendar_id != target_id else "calendar_event_web_update_synced"
        self.history.record(action, actor, "calendar", event["event_id"], {"event_id": event["event_id"], "from": source_calendar_id, "to": target_id, "resource": resource})

    def record_event_delete(self, event: dict[str, Any], actor: str) -> None:
        """Publish a web-originated deletion to the CalDAV sync journal."""
        calendar_id = event.get("calendar_id") or "default"
        calendar = self.get(calendar_id, actor, write=True)
        resource = event.get("caldav_resource") or f'{event["event_id"]}.ics'
        with exclusive_file_lock(self.lock):
            self._bump(calendar_id, calendar["owner"], resource, True)
        self.history.record("calendar_event_web_deleted", actor, "calendar", event["event_id"], {"event_id": event["event_id"], "calendar_id": calendar_id, "resource": resource})

    def sync_changes(self, calendar_id: str, actor: str, token: str = "") -> tuple[list[dict[str, Any]], str]:
        with exclusive_file_lock(self.lock):
            calendar = self.get(calendar_id, actor)
            events = self.events._read()
            pending = events.get(ANDROID_DAV_PENDING)
            if (isinstance(pending, dict) and pending.get("calendar_id") == calendar_id
                    and pending.get("owner") == calendar.get("owner")):
                self.flush_android_import_sync_locked(events)
                calendar = self.get(calendar_id, actor)
            return self._sync_changes_locked(calendar_id, actor, token, calendar)

    def _sync_changes_locked(self, calendar_id, actor, token, calendar):
        current = int(calendar.get("sync_revision", 0))
        if not token:
            changes = [{"resource": e.get("caldav_resource") or f'{e["event_id"]}.ics', "deleted": False, "revision": current} for e in self.resource_events(calendar_id, actor)]
        else:
            prefix = f"urn:simpleoffice:caldav:{calendar_id}:"
            if not token.startswith(prefix) or not token[len(prefix):].isdigit():
                raise ValueError("invalid sync token")
            revision = int(token[len(prefix):]); log = calendar.get("sync_log", [])
            oldest = min((int(x["revision"]) for x in log), default=current)
            if revision > current or (revision < oldest - 1 and revision != current):
                raise ValueError("expired sync token")
            changes = [x for x in log if int(x["revision"]) > revision]
        return changes, f"urn:simpleoffice:caldav:{calendar_id}:{current}"

    @staticmethod
    def etag(event: dict[str, Any]) -> str:
        seed = json.dumps({k: event.get(k) for k in ("event_id", "updated_at", "status", "sequence", "raw_ics")}, sort_keys=True)
        return '"' + hashlib.sha256(seed.encode()).hexdigest() + '"'

    @staticmethod
    def can_read(calendar: dict[str, Any], actor: str) -> bool:
        return calendar.get("owner") == actor or calendar.get("access", {}).get(actor) in {"read", "edit"}

    @staticmethod
    def can_write(calendar: dict[str, Any], actor: str) -> bool:
        return calendar.get("owner") == actor or calendar.get("access", {}).get(actor) == "edit"

    def _bump(self, calendar_id: str, owner: str, resource: str, deleted: bool) -> None:
        self._append_sync_changes_locked(calendar_id, owner, [(resource, deleted)])

    def _append_sync_changes_locked(self, calendar_id, owner, changes, *, android_batch=""):
        data = self._read()
        calendar = self._stored(data, calendar_id, owner)
        if calendar.get("owner") != owner:
            raise ValueError("calendar owner changed")
        if android_batch and calendar.get("android_import_sync_batch") == android_batch:
            return
        revision = int(calendar.get("sync_revision", 0))
        changed_at = utc_now()
        log = list(calendar.get("sync_log", []))
        for resource, deleted in changes:
            revision += 1
            log.append({"revision": revision, "resource": resource, "deleted": deleted, "at": changed_at})
        calendar.update(sync_revision=revision, updated_at=changed_at, sync_log=log[-1000:])
        if android_batch:
            calendar["android_import_sync_batch"] = android_batch
        atomic_json_write(self.path, data)

    def flush_android_import_sync_locked(self, events):
        """Finish a durable Android import handoff under the normal calendar lock.

        Events and their pending batch were committed together. A journal failure
        leaves that batch recoverable; a failure clearing it cannot replay revisions.
        """
        pending = events.get(ANDROID_DAV_PENDING)
        if pending is None:
            return
        if not isinstance(pending, dict):
            raise ValueError("invalid Android calendar sync batch")
        calendar_id, owner, batch, resources = (pending.get(key) for key in ("calendar_id", "owner", "batch", "resources"))
        if (not isinstance(calendar_id, str) or not CALENDAR_ID.fullmatch(calendar_id)
                or not isinstance(owner, str) or not owner or not isinstance(batch, str) or not _ANDROID_BATCH.fullmatch(batch)
                or not isinstance(resources, list) or not 1 <= len(resources) <= 25
                or any(not isinstance(item, str) or not _ANDROID_RESOURCE.fullmatch(item) for item in resources)
                or len(set(resources)) != len(resources)):
            raise ValueError("invalid Android calendar sync batch")
        self._append_sync_changes_locked(calendar_id, owner, [(resource, False) for resource in resources],
                                         android_batch=batch)
        del events[ANDROID_DAV_PENDING]
        atomic_json_write(self.events.path, events)

    def _stored(self, data: dict[str, Any], calendar_id: str, actor: str) -> dict[str, Any]:
        item = next((c for c in data["calendars"] if c.get("calendar_id") == calendar_id and (calendar_id != "default" or c.get("owner") == actor)), None)
        if item is None and calendar_id == "default":
            item = self.default(actor); item["created_at"] = utc_now(); data["calendars"].append(item)
        if item is None:
            raise ValueError("calendar not found")
        return item

    def _read(self) -> dict[str, Any]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) and isinstance(value.get("calendars"), list) else {"calendars": []}
        except (OSError, json.JSONDecodeError):
            return {"calendars": []}

    def _read_auth(self) -> dict[str, Any]:
        try:
            value = json.loads(self.auth_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) and isinstance(value.get("accounts"), list) else {"accounts": []}
        except (OSError, json.JSONDecodeError):
            return {"accounts": []}

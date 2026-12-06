"""Read-only comparison of exactly linked, owner-authorized Android records."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .android_sync_baseline import import_origin, plan_from_origin
from .android_sync_contact_import import CONTACT_DETAILS
from .android_sync_reconcile import Decision, birthday_conflict
from .android_sync_review import _calendar, _contact
from .android_sync_targets import calendar_import_state, contact_import_state, source_key
from .contact_birthdays import normal_birthday
from .contact_store import ContactStore


def _contact_office(device_id, row):
    fields = row.get("fields")
    if not isinstance(fields, dict):
        raise ValueError("Invalid contact fields")
    extra = {"phone": [], "email": []}
    for key, value in fields.items():
        if isinstance(key, str) and key.startswith("vcard_") and isinstance(value, str):
            name = ContactStore._vcard_property_name(value)
            kind = {"TEL": "phone", "EMAIL": "email"}.get(name)
            if kind:
                safe = ContactStore._safe_raw_vcard_line(value)
                if not safe:
                    raise ValueError("Invalid contact detail")
                extra[kind].append(ContactStore._unescape_vcard_text(safe.partition(":")[2]))
    values = {}
    for kind in extra:
        primary = fields.get(kind, "")
        if not isinstance(primary, str):
            raise ValueError("Invalid primary contact detail")
        values[kind] = sorted({item for item in [primary, *extra[kind]] if item})
    original_birthday = fields.get("birthday", "")
    birthday = normal_birthday(original_birthday)
    if original_birthday and not birthday:
        raise ValueError("Invalid contact birthday")
    return {"id": device_id, **_contact({
        "name": fields.get("display_name", ""), "first_name": fields.get("first_name", ""),
        "last_name": fields.get("last_name", ""), "phones": values["phone"],
        "emails": values["email"], "birthday": birthday,
    })}


def _utc_moment(text, zone):
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        if not zone:
            raise ValueError("A local appointment has no timezone")
        setting = ZoneInfo(zone)
        first = moment.replace(tzinfo=setting, fold=0)
        second = moment.replace(tzinfo=setting, fold=1)
        if first.utcoffset() != second.utcoffset():
            raise ValueError("Ambiguous or nonexistent local appointment time")
        moment = first
    if moment.microsecond:
        raise ValueError("The Android contract is second-precision")
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _calendar_office(device_id, row):
    recurrence = row.get("recurrence") or {}
    if (row.get("status", "active") != "active" or not isinstance(recurrence, dict)
            or any(recurrence.get(field) for field in ("rrule", "rdates", "exdates"))
            or row.get("recurrence_overrides")):
        raise ValueError("This event is no longer a supported single appointment")
    first, last = row.get("start"), row.get("end")
    if not first or not last or not isinstance(first, str) or not isinstance(last, str):
        raise ValueError("Missing appointment times")
    all_day = len(first) == 10 and len(last) == 10
    zone = row.get("timezone", "")
    if not isinstance(zone, str):
        raise ValueError("Unknown event timezone")
    if all_day:
        zone = "UTC"
    else:
        first, last = _utc_moment(first, zone), _utc_moment(last, zone)
        zone = zone or "UTC"
    return {"id": device_id, **_calendar({"title": row.get("title"), "start": first,
                                         "end": last, "all_day": all_day, "timezone": zone,
                                         "location": row.get("location", "")})}


def compare_linked(root, actor, principal, secret, batch):
    if batch.source == "contacts":
        _, _, linked, _ = contact_import_state(ContactStore(root), actor, principal, batch)
    else:
        _, events, _ = calendar_import_state(root, actor, principal, batch)
        linked = {identity: ("active", row) for identity, row in events.items()}
    result = []
    for device in batch.rows:
        identity = source_key(batch, principal, device["id"])
        state, office = linked.get(identity, ("unlinked", None))
        item = {"id": device["id"], "state": state}
        if state == "active" and "series" in device:
            item["state"] = "unavailable"
            result.append(item)
            continue
        if state != "active":
            result.append(item)
            continue
        try:
            supported = (_contact_office(device["id"], office) if batch.source == "contacts"
                         else _calendar_office(device["id"], office))
            diff = plan_from_origin(secret, principal, batch.source, identity, office.get("source"), device, supported)
        except (ValueError, KeyError, TypeError, OverflowError):
            item["state"] = "unavailable"
        else:
            if batch.source == "contacts" and diff.decision is Decision.IMPORT:
                removed = [field for field, _ in diff.to_office if field in CONTACT_DETAILS
                           and not set(supported[field]).issubset(device[field])]
                if removed:
                    item.update(state="review", to_office=[], to_android=[], conflicts=[
                        {"field": field, "android": device[field], "office": supported[field]} for field in removed
                    ])
                    result.append(item)
                    continue
            item["state"] = diff.decision.value
            if batch.source == "contacts" and birthday_conflict(diff, device, supported):
                item["state"] = "birthday-conflict"
            if (diff.decision is Decision.IN_SYNC
                    and (batch.source == "contacts" or office.get("visibility") == "private")
                    and import_origin(secret, principal, batch.source, identity, device)["baseline_v1"]
                    != office["source"].get("baseline_v1")):
                item["state"] = "confirm-common"
            item["to_office"] = [field for field, _ in diff.to_office]
            item["to_android"] = [field for field, _ in diff.to_android]
            item["conflicts"] = [{"field": conflict.field, "android": conflict.android, "office": conflict.office}
                                 for conflict in diff.conflicts]
        result.append(item)
    return result

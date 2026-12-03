"""Account-bound field stamps for the last deliberately accepted common state."""
import hmac
import re

from .android_sync_reconcile import reconcile_against
from .android_sync_review import ANDROID_IMPORT_PROVIDER, CALENDAR, CONTACT, canonical


def _projection(source, record):
    names = CONTACT if source == "contacts" else CALENDAR if source == "calendar" else ()
    if not names or not isinstance(record, dict) or set(record) != set(names) | {"id"}:
        raise ValueError("Invalid Android field projection")
    value = {name: record[name] for name in names}
    if source == "contacts":
        for name in ("phones", "emails"):
            items = value[name]
            if (type(items) not in (list, tuple) or len(items) > 8
                    or any(type(item) is not str for item in items) or len(set(items)) != len(items)):
                raise ValueError("Invalid Android field values")
            value[name] = tuple(sorted(items))
    if source == "calendar" and value["all_day"] is True:
        value["timezone"] = "UTC"  # A date-only event has no instant to shift.
    if source == "contacts" and not value["name"]:
        value["name"] = " ".join(part for part in (value["first_name"], value["last_name"]) if part)
    return value


def _stamp(secret, actor, source, identity, field, value):
    return hmac.digest(secret, canonical(["android-common-fields-v1", actor, source, identity, field, value]),
                       "sha256").hex()


def import_origin(secret, actor, source, identity, record):
    """Attach the accepted supported-field snapshot without keeping a second copy of values."""
    row = _projection(source, record)
    return {
        "provider": ANDROID_IMPORT_PROVIDER, "source_id": identity,
        "baseline_v1": {field: _stamp(secret, actor, source, identity, field, val) for field, val in row.items()},
    }


def plan_from_origin(secret, actor, source, identity, origin, android, office):
    """An old or invalid baseline never grants an implicit direction for a difference."""
    device_fields = _projection(source, android) if android is not None else None
    office_fields = _projection(source, office) if office is not None else None
    stamps = origin.get("baseline_v1") if (isinstance(origin, dict)
             and origin.get("provider") == ANDROID_IMPORT_PROVIDER and origin.get("source_id") == identity) else None
    if (device_fields is None or office_fields is None or not isinstance(stamps, dict)
            or set(stamps) != set(device_fields)
            or any(not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value) for value in stamps.values())):
        return reconcile_against(android=device_fields, office=office_fields)

    def matches(field, value):
        return hmac.compare_digest(stamps[field], _stamp(secret, actor, source, identity, field, value))

    return reconcile_against(android=device_fields, office=office_fields, matches_baseline=matches)

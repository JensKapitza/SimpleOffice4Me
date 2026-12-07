"""Minimal, bounded projections for the foreground APK's own Android providers."""
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import hmac
import json
import re
from unicodedata import category, normalize
from zoneinfo import ZoneInfo

from flask import current_app
from .android_sync_review import ANDROID_IMPORT_PROVIDER
from .calendar_collections import CalendarCollections
from .contact_birthdays import birthday_match_keys, birthday_warning_ids, normal_birthday
from .contact_store import ContactStore

MAX_ROWS = 100
CONTACT_PAGE_SIZE = 25
MAX_CONTACT_ROWS = 1000
CALENDAR_PAGE_SIZE = 25
MAX_CALENDAR_ROWS = 1000
MAX_CALENDAR_SELECTION = 8
BIRTHDAYS = "simpleoffice:birthdays"
BIRTHDAYS_LABEL = "Geburtstage"
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_CONTACT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._~-]{0,127}")
_EVENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:@+~-]{0,159}")


def principal_id(user):
    seed = current_app.secret_key
    key = seed.encode() if isinstance(seed, str) else seed
    identity = f"android-managed-v1:{user['id']}:{user['username']}".encode()
    return hmac.digest(key, identity, "sha256").hex()


def contact_rows(root, actor, *, limit=MAX_ROWS):
    return [row for row, _ in _contact_projection(root, actor, limit=limit)]


def _contact_projection(root, actor, *, limit, birthdays_only=False):
    store = ContactStore(root)
    allowed = store.vcard_export_fields()
    if birthdays_only and "birthday" not in allowed:
        return
    count = 0
    for item in store.contacts(actor):
        source = item.get("source")
        if not birthdays_only and isinstance(source, dict) and source.get("provider") == ANDROID_IMPORT_PROVIDER:
            continue
        values = item["fields"]
        birthday = normal_birthday(values.get("birthday", "")) if "birthday" in allowed else ""
        if birthdays_only and not birthday:
            continue
        name = str(values.get("display_name", ""))[:250] if "display_name" in allowed else ""
        first = str(values.get("first_name", ""))[:120] if "name" in allowed else ""
        last = str(values.get("last_name", ""))[:120] if "name" in allowed else ""
        if not (name or first or last):
            continue
        row = {"id": str(item["contact_id"]), "name": name or f"{first} {last}".strip(),
                       "first_name": first, "last_name": last,
                       "phone": str(values.get("phone", ""))[:256] if "phone" in allowed else "",
                       "email": str(values.get("email", ""))[:320] if "email" in allowed else "",
                       "birthday": birthday}
        count += 1
        if count > limit:
            raise OverflowError("too many contact rows")
        keys = None
        if birthdays_only:
            # Secondary email participates only when export permits email.
            # Match keys stay server-side; never include them in either payload.
            match_fields = dict(values, email=row["email"], phone=row["phone"])
            keys = birthday_match_keys(match_fields, allow_email="email" in allowed)
        yield row, keys


def contact_page(root, actor, principal, offset, revision):
    """Return one bounded slice of a single, account-bound export revision."""
    if (type(offset) is not int or not 0 <= offset < MAX_CONTACT_ROWS
            or offset % CONTACT_PAGE_SIZE or type(revision) is not str
            or (offset == 0 and revision) or (offset != 0 and not re.fullmatch(r"[a-f0-9]{64}", revision))):
        raise ValueError("invalid contact snapshot pagination")
    rows = sorted(contact_rows(root, actor, limit=MAX_CONTACT_ROWS), key=lambda row: row["id"])
    if any(not _CONTACT_ID.fullmatch(row["id"]) for row in rows) or len({row["id"] for row in rows}) != len(rows):
        raise ValueError("ambiguous contact identity")
    encoded = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    tag = hmac.digest(bytes.fromhex(principal), encoded, "sha256").hex()
    if offset and (not hmac.compare_digest(revision, tag) or offset >= len(rows)):
        raise SnapshotChanged("contact snapshot changed")
    end = offset + CONTACT_PAGE_SIZE
    return {"principal": principal, "rows": rows[offset:end],
            "revision": tag, "next_offset": end if end < len(rows) else None}


class SnapshotChanged(ValueError):
    """A read-only export changed before all pages were received."""


def _moment(value, tz, all_day=False):
    if all_day:
        return datetime.combine(date.fromisoformat(value[:10]), datetime.min.time(), tzinfo=timezone.utc)
    observed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return observed if observed.tzinfo else observed.replace(tzinfo=ZoneInfo(tz))


def _millis(when):
    return int(when.timestamp() * 1000)


def _ical_dates(values, tz, all_day):
    return ",".join(_moment(v, tz, all_day).astimezone(timezone.utc).strftime("%Y%m%d" if all_day else "%Y%m%dT%H%M%SZ") for v in values)


def event_rows(calendar, event):
    calendar_id = calendar["calendar_id"]
    event_id = str(event["event_id"])
    all_day = len(event["start"]) == 10
    tz = "UTC" if all_day else event.get("timezone") or calendar.get("timezone") or "UTC"
    start = _moment(event["start"], tz, all_day)
    end = _moment(event["end"], tz, all_day) if event.get("end") else start + timedelta(days=1 if all_day else 0, minutes=0 if all_day else 1)
    rec = event.get("recurrence") or {}
    master = {"id": event_id, "calendar_id": calendar_id, "calendar_name": calendar["name"],
              "calendar_timezone": calendar.get("timezone") or "UTC",
              "title": event["title"][:250], "description": "",
              "start_ms": _millis(start), "end_ms": _millis(end), "timezone": tz, "all_day": all_day,
              "rrule": rec.get("rrule", ""), "rdate": _ical_dates(rec.get("rdates", []), tz, all_day),
              "exdate": _ical_dates(rec.get("exdates", []), tz, all_day),
              "cancelled": event.get("status") == "cancelled"}
    yield master
    for item in event.get("recurrence_overrides", []):
        original = _moment(item["recurrence_id"], tz, all_day)
        changed = _moment(item["start"], tz, all_day) if item.get("start") else original
        changed_end = _moment(item["end"], tz, all_day) if item.get("end") else changed + (end - start)
        key = sha256((event_id + "|" + str(_millis(original))).encode()).hexdigest()
        yield {**master, "id": key, "original_id": event_id, "original_start_ms": _millis(original),
               "start_ms": _millis(changed), "end_ms": _millis(changed_end),
               "title": (item.get("title") or master["title"])[:250], "rrule": "", "rdate": "", "exdate": "",
               "cancelled": item.get("status") == "cancelled"}


def _birthday_rows(root, actor, limit, label):
    projected = list(_contact_projection(root, actor, limit=limit, birthdays_only=True))
    warnings = birthday_warning_ids(
        [{"contact_id": row["id"], "fields": row} for row, _ in projected],
        keys_by_id={row["id"]: keys for row, keys in projected},
    )
    for row, _ in projected:
        birthday = row["birthday"]
        # 2000 anchors yearly recurrence (including Feb 29) but is not a birth year.
        base = "2000-" + birthday[-5:]
        warning = row["id"] in warnings
        title = ("! Geburtstag prüfen: " if warning else "Geburtstag: ") + row["name"]
        yield from event_rows({"calendar_id": BIRTHDAYS, "name": label, "timezone": "UTC"},
                             {"event_id": sha256(("birthday|" + row["id"]).encode()).hexdigest(),
                              "title": title, "start": base,
                              "recurrence": {"rrule": "FREQ=YEARLY"}})


def calendar_picker_choices(choices):
    # Keep a unique name unchanged. Prefix duplicate names with the already
    # visible identifier so it survives the Android dialog's label truncation.
    named = [(item, " ".join(normalize("NFKC", item["name"]).split()).casefold()) for item in choices]
    occurrences = Counter(key for _, key in named)
    return [
        {**item, "picker_label": f'{item["calendar_id"]} · {item["name"]}' if occurrences[key] > 1 else item["name"]}
        for item, key in named
    ]


def calendar_rows(root, actor, selected, birthdays_allowed, *, limit=MAX_ROWS):
    if (not 1 <= len(selected) <= MAX_CALENDAR_SELECTION or any(i != BIRTHDAYS and not _ID.fullmatch(i) for i in selected)
            or len(set(selected)) != len(selected) or (BIRTHDAYS in selected and not birthdays_allowed)):
        raise ValueError("invalid calendar selection")
    store = CalendarCollections(root)
    visible = store.calendars(actor)
    if birthdays_allowed:
        visible.append({"calendar_id": BIRTHDAYS, "name": BIRTHDAYS_LABEL})
    labels = {}
    for item in calendar_picker_choices(visible):
        # The Android JSON validator uses UTF-16 units. Trim without cutting
        # a surrogate pair, keeping the complete leading source ID.
        plain = "".join(" " if category(ch) in {"Cc", "Cf", "Cs"} else ch for ch in item["picker_label"])
        label = " ".join(plain.split()) or item["calendar_id"]
        prefix = label.encode("utf-16-le")[:320]
        labels.setdefault(item["calendar_id"], prefix.decode("utf-16-le", errors="ignore"))
    rows = []
    for calendar_id in selected:
        if calendar_id == BIRTHDAYS:
            rows.extend(_birthday_rows(root, actor, limit, labels[calendar_id]))
        else:
            calendar = {**store.get(calendar_id, actor), "name": labels[calendar_id]}
            for event in store.resource_events(calendar_id, actor):
                source = event.get("source")
                # The external Android calendar already contains this event.
                # Until the device-aware reconcile path exists, do not mirror it
                # as another Android event under the SimpleOffice account.
                if isinstance(source, dict) and source.get("provider") == ANDROID_IMPORT_PROVIDER:
                    continue
                rows.extend(event_rows(calendar, event))
                if len(rows) > limit:
                    raise OverflowError("too many event rows")
        if len(rows) > limit:
            raise OverflowError("too many event rows")
    return rows


def calendar_page(root, actor, principal, selected, birthdays_allowed, offset, revision):
    """Bind pages to account, ordered calendar choices and a complete stable snapshot."""
    if (type(offset) is not int or not 0 <= offset < MAX_CALENDAR_ROWS
            or offset % CALENDAR_PAGE_SIZE or type(revision) is not str
            or (offset == 0 and revision) or (offset and not re.fullmatch(r"[a-f0-9]{64}", revision))):
        raise ValueError("invalid calendar snapshot pagination")
    rows = calendar_rows(root, actor, selected, birthdays_allowed, limit=MAX_CALENDAR_ROWS)
    # Authoritative masters precede their exceptions, including across page boundaries.
    rows.sort(key=lambda row: (row["calendar_id"], bool(row.get("original_id")), row["id"]))
    if any(not _EVENT_ID.fullmatch(row["id"]) for row in rows) or len({
        (row["calendar_id"], row["id"]) for row in rows
    }) != len(rows):
        raise ValueError("ambiguous calendar event identity")
    encoded = json.dumps(["calendar-v1", selected, rows], sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode()
    tag = hmac.digest(bytes.fromhex(principal), encoded, "sha256").hex()
    if offset and (not hmac.compare_digest(revision, tag) or offset >= len(rows)):
        raise SnapshotChanged("calendar snapshot changed")
    end = offset + CALENDAR_PAGE_SIZE
    return {"principal": principal, "rows": rows[offset:end],
            "revision": tag, "next_offset": end if end < len(rows) else None}

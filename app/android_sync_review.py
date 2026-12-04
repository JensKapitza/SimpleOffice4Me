"""Canonical, bounded Android import previews, private session-bound approval."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
import hashlib
import hmac
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ANDROID_IMPORT_PROVIDER = "android_device_sources"
MAX_ROWS = 25
MAX_PAYLOAD_BYTES = 48_000
APPROVAL_SECONDS = 300
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+~-]{0,159}")
_SCOPE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
_HEX = re.compile(r"[0-9a-f]{64}")
_CLOCK = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_SERIES = re.compile(r"FREQ=(DAILY|WEEKLY);(?:INTERVAL=([1-4]);)?COUNT=([1-9][0-9]?)")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_BIRTHDAY = re.compile(r"(?:[0-9]{4}|-)-[0-9]{2}-[0-9]{2}")
CONTACT = ("name", "first_name", "last_name", "phones", "emails", "birthday")
CALENDAR = ("title", "start", "end", "all_day", "timezone", "location")


class StaleReview(ValueError):
    """The reviewed context no longer matches."""


def _identifier(value, pattern=_ID):
    if type(value) is not str or not pattern.fullmatch(value):
        raise ValueError("Invalid source identifier")
    return value


def _text(value, maximum, *, required=False):
    if type(value) is not str or len(value) > maximum or value != value.strip() or (required and not value):
        raise ValueError("Invalid record text")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("Invalid control characters")
    value.encode("utf-8", errors="strict")
    return value


def _strings(value, maximum):
    if type(value) is not list or len(value) > 8:
        raise ValueError("Invalid contact details")
    items = [_text(item, maximum, required=True) for item in value]
    if len(set(items)) != len(items):
        raise ValueError("Duplicate contact details")
    return sorted(items)


def _contact(row):
    name = _text(row["name"], 250)
    first, last = _text(row["first_name"], 120), _text(row["last_name"], 120)
    if not (name or first or last):
        raise ValueError("A contact name is required")
    birthday = _text(row["birthday"], 10)
    if birthday:
        if not _BIRTHDAY.fullmatch(birthday):
            raise ValueError("Invalid birthday")
        date.fromisoformat("2000" + birthday[1:] if birthday.startswith("--") else birthday)
    return dict(name=name, first_name=first, last_name=last, birthday=birthday,
                phones=_strings(row["phones"], 256), emails=_strings(row["emails"], 320))


def _calendar(row):
    all_day = row["all_day"]
    if type(all_day) is not bool:
        raise ValueError("Invalid all-day flag")
    first = _text(row["start"], 20, required=True)
    last = _text(row["end"], 20, required=True)
    pattern, parse = (_DAY, date.fromisoformat) if all_day else (_CLOCK, datetime.fromisoformat)
    if not pattern.fullmatch(first) or not pattern.fullmatch(last) or parse(last) <= parse(first):
        raise ValueError("Invalid event time range")
    timezone = _text(row["timezone"], 80, required=True)
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError("Unknown event timezone") from None
    return dict(title=_text(row["title"], 250, required=True), start=first, end=last,
                all_day=all_day, timezone=timezone, location=_text(row["location"], 250))


def _calendar_series(value, event):
    """Only finite UTC series with explicit, semantically valid exclusions."""
    if type(value) is not dict or set(value) != {"rrule", "exdates"} or event["timezone"] != "UTC":
        raise ValueError("Unsupported Android series")
    rule = _SERIES.fullmatch(_text(value["rrule"], 60, required=True))
    if not rule or not 2 <= int(rule[3]) <= 52:
        raise ValueError("Unsupported Android series rule")
    all_day = event["all_day"]
    parse, pattern = (date.fromisoformat, _DAY) if all_day else (datetime.fromisoformat, _CLOCK)
    start, end = parse(event["start"]), parse(event["end"])
    unit = timedelta(days=(7 if rule[1] == "WEEKLY" else 1) * int(rule[2] or 1))
    count = int(rule[3])
    if end - start > unit:
        raise ValueError("Overlapping Android series instances")
    # Reject dates beyond the supported calendar without overflowing later expansion.
    end + (count - 1) * unit
    exdates = value["exdates"]
    if type(exdates) is not list or len(exdates) >= count:
        raise ValueError("Invalid Android series exclusions")
    dates = set()
    for entry in exdates:
        if not pattern.fullmatch(_text(entry, 20, required=True)):
            raise ValueError("Invalid Android exclusion date")
        diff = parse(entry) - start
        if diff < timedelta(0) or diff % unit or diff // unit >= count or entry in dates:
            raise ValueError("Android exclusion is not a unique occurrence")
        dates.add(entry)
    return {"rrule": f"FREQ={rule[1]};INTERVAL={int(rule[2] or 1)};COUNT={count}", "exdates": sorted(dates)}



def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


@dataclass(frozen=True, slots=True)
class ReviewBatch:
    source: str
    enrollment: str
    android_scope: str
    office_scope: str
    encoded_rows: bytes

    @property
    def rows(self):
        return json.loads(self.encoded_rows)


def prepare_batch(source, payload, *, allow_series=False):
    if source not in ("contacts", "calendar") or type(payload) is not dict:
        raise ValueError("Unsupported Android import source")
    if set(payload) != {"enrollment", "android_scope", "office_scope", "rows"}:
        raise ValueError("Unexpected Android batch fields")
    enrollment = _identifier(payload["enrollment"], _HEX)
    native = _identifier(payload["android_scope"])
    office = _identifier(payload["office_scope"], _SCOPE)
    if (source == "contacts" and office != "personal") or (source == "calendar" and native == "generated-birthdays"):
        raise ValueError("Invalid Android scope or destination")
    rows = payload["rows"]
    if type(rows) is not list or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("Invalid Android batch size")
    normalized, seen = [], set()
    fields = set(CONTACT if source == "contacts" else CALENDAR) | {"id"}
    for row in rows:
        if type(row) is not dict:
            raise ValueError("Invalid Android record")
        has_series = allow_series and source == "calendar" and "series" in row
        if set(row) != fields | ({"series"} if has_series else set()):
            raise ValueError("Partial or unsupported Android record")
        handle = _identifier(row["id"])
        if handle in seen:
            raise ValueError("Duplicate Android record identity")
        seen.add(handle)
        item = {"id": handle, **(_contact(row) if source == "contacts" else _calendar(row))}
        if has_series:
            try:
                item["series"] = _calendar_series(row["series"], item)
            except OverflowError as error:
                raise ValueError("Android series exceeds date range") from error
        normalized.append(item)
    encoded = canonical(sorted(normalized, key=lambda row: row["id"]))
    if len(encoded) > MAX_PAYLOAD_BYTES:
        raise ValueError("Android review is too large")
    return ReviewBatch(source, enrollment, native, office, encoded)


def _stamp(key, batch, actor, session, target_revision, expires, purpose):
    context = canonical([
        _identifier(purpose), _identifier(actor), _identifier(session, _HEX),
        batch.source, batch.enrollment, batch.android_scope, batch.office_scope,
        hashlib.sha256(batch.encoded_rows).hexdigest(), _identifier(target_revision, _HEX), expires,
    ])
    return hmac.digest(key, context, "sha256").hex()


def issue_review(key, batch, *, actor, session, target_revision, now, purpose="android-foreground-review-v1"):
    expires = now + APPROVAL_SECONDS
    return f"{expires}.{_stamp(key, batch, actor, session, target_revision, expires, purpose)}"


def confirm_review(key, batch, token, *, actor, session, target_revision, now, purpose="android-foreground-review-v1"):
    if type(token) is not str or len(token) > 80:
        raise StaleReview("Invalid review token")
    raw_time, _, digest = token.partition(".")
    if not re.fullmatch(r"[1-9][0-9]{0,14}", raw_time) or not _HEX.fullmatch(digest):
        raise StaleReview("Invalid review token")
    expires = int(raw_time)
    if not now < expires <= now + APPROVAL_SECONDS:
        raise StaleReview("Expired review token")
    if not hmac.compare_digest(digest, _stamp(key, batch, actor, session, target_revision, expires, purpose)):
        raise StaleReview("Android batch or destination changed")

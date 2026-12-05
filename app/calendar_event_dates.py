"""Preserve calendar dates without coercing them to midnight timestamps."""

from datetime import date, datetime, timedelta, timezone
import re
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from .recurrence import parse_ical_datetime

_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DATE_DURATION = re.compile(r"\+?P([0-9]{1,9})([DW])", re.IGNORECASE)
_TIMED_DURATION = re.compile(
    r"\+?P(?:(?P<weeks>[0-9]{1,9})W|(?:(?P<days>[0-9]{1,9})D)?"
    r"(?:T(?=[0-9])(?:(?P<hours>[0-9]{1,9})H)?(?:(?P<minutes>[0-9]{1,9})M)?"
    r"(?:(?P<seconds>[0-9]{1,9})S)?)?)",
    re.IGNORECASE,
)


def is_calendar_date(value: object) -> bool:
    return isinstance(value, str) and _ISO_DATE.fullmatch(value) is not None


def all_day_end(start: str, end: str = "", duration: str = "") -> str:
    """Return the exclusive end of an RFC 5545 DATE event."""
    starts_on = date.fromisoformat(start)
    if end:
        if duration or not is_calendar_date(end):
            raise ValueError("An all-day event needs a DATE end or a day/week duration")
        ends_on = date.fromisoformat(end)
    else:
        days = 1
        if duration:
            match = _DATE_DURATION.fullmatch(duration.strip())
            if not match:
                raise ValueError("All-day event duration must be in days or weeks")
            days = int(match[1]) * (7 if match[2].upper() == "W" else 1)
        try:
            ends_on = starts_on + timedelta(days=days)
        except OverflowError as exc:
            raise ValueError("All-day event end is out of range") from exc
    if ends_on <= starts_on:
        raise ValueError("The exclusive all-day event end must follow the start date")
    return ends_on.isoformat()


def _timed_end(start: str, tzid: str, duration: str) -> str:
    """Apply nominal days first, then elapsed time, as in RFC 5545 §3.3.6."""
    match = _TIMED_DURATION.fullmatch(duration.strip())
    if not match:
        raise ValueError("Invalid timed event duration")
    parts = {key: int(value or 0) for key, value in match.groupdict().items()}
    if not any(parts.values()):
        raise ValueError("Timed event duration must be positive")
    starts_at = datetime.fromisoformat(start)
    zone = ZoneInfo(tzid) if tzid else None
    local_start = starts_at.replace(tzinfo=zone) if zone else starts_at
    nominal_days = parts["weeks"] * 7 + parts["days"]
    try:
        # Keep the original instant for pure time durations, including a repeated local hour.
        local_end = local_start + timedelta(days=nominal_days) if nominal_days else local_start
        elapsed = timedelta(hours=parts["hours"], minutes=parts["minutes"], seconds=parts["seconds"])
        if zone and elapsed:
            local_end = (local_end.astimezone(timezone.utc) + elapsed).astimezone(zone)
        elif elapsed:
            local_end += elapsed
    except OverflowError as exc:
        raise ValueError("Timed event end is out of range") from exc
    return local_end.isoformat(timespec="seconds" if local_end.second else "minutes")


def parse_event_span(fields: dict, default_tzid: str = "") -> tuple[str, str, str]:
    start, tzid, date_only = parse_ical_datetime(*fields["DTSTART"], default_tzid, preserve_seconds=True)
    end = parse_ical_datetime(*fields["DTEND"], tzid, preserve_seconds=True)[0] if "DTEND" in fields else ""
    if "DURATION" in fields:
        if "DTEND" in fields:
            raise ValueError("An event cannot specify both DTEND and DURATION")
        duration = fields["DURATION"][1]
        if not duration.strip():
            raise ValueError("Event duration is empty")
        end = all_day_end(start, duration=duration) if date_only else _timed_end(start, tzid, duration)
    elif date_only:
        end = all_day_end(start, end)
    return start, end, tzid


def ical_temporal(name: str, value: str, stamp: Callable[[str], str]) -> str:
    if is_calendar_date(value):
        return f"{name};VALUE=DATE:{date.fromisoformat(value).isoformat().replace('-', '')}"
    return f"{name}:{stamp(value)}"


def ical_temporal_list(name: str, values: Iterable[str], stamp: Callable[[str], str]) -> list[str]:
    """Serialize each value type separately instead of mixing DATE and DATE-TIME."""
    dates = []
    times = []
    for value in values:
        if is_calendar_date(value):
            dates.append(date.fromisoformat(value).isoformat().replace("-", ""))
        else:
            times.append(stamp(value))
    return ([f"{name};VALUE=DATE:" + ",".join(dates)] if dates else []) + (
        [f"{name}:" + ",".join(times)] if times else []
    )

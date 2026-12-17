"""Lossless minute accounting for explicitly bounded clock intervals."""

from collections.abc import Callable, Iterator
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def minutes_by_local_date(start: datetime, end: datetime, zone: ZoneInfo) -> Iterator[tuple[date, int]]:
    """Partition a confirmed interval; never synthesize an ending for an open shift.

    Minutes are counted at the instant they complete, so splitting at midnight
    cannot erase or mint a minute. The caller must enforce month finalization.
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("clock interval requires explicit UTC offsets")
    origin = start.astimezone(timezone.utc)
    finish = end.astimezone(timezone.utc)
    if finish < origin or finish - origin > timedelta(hours=25):
        raise ValueError("clock interval is inconsistent or requires manual review")
    cursor = origin
    credited = 0
    while cursor < finish:
        shown = cursor.astimezone(zone).date()
        midnight = datetime.combine(shown + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
        endpoint = min(midnight, finish)
        if endpoint <= cursor:
            raise ValueError("local date did not advance")
        elapsed_minutes = (endpoint - origin) // timedelta(minutes=1)
        yield shown, elapsed_minutes - credited
        cursor, credited = endpoint, elapsed_minutes


def confirmed_shift_minutes(
    punches: list[tuple[str, datetime]], zone: ZoneInfo,
) -> dict[date, tuple[int, int]]:
    """Allocate a single explicit in-to-out shift; no credit from partial records."""
    if len(punches) < 2 or punches[0][0] != "clock_in" or punches[-1][0] != "clock_out":
        raise ValueError("one confirmed clock-in and clock-out are required")
    if len(punches) > 1024 or any(stamp.utcoffset() is None for _, stamp in punches):
        raise ValueError("invalid clock records")
    if not timedelta() <= punches[-1][1].astimezone(timezone.utc) - punches[0][1].astimezone(timezone.utc) <= timedelta(hours=25):
        raise ValueError("clock interval requires manual review")
    totals: dict[date, tuple[int, int]] = {}
    previous_action, previous_time = punches[0]
    for action, stamp in punches[1:]:
        if previous_action in {"clock_in", "break_end"} and action in {"break_start", "clock_out"}:
            paused = False
        elif previous_action == "break_start" and action == "break_end":
            paused = True
        else:
            raise ValueError("inconsistent clock sequence")
        for shown, minutes in minutes_by_local_date(previous_time, stamp, zone):
            work, pauses = totals.get(shown, (0, 0))
            totals[shown] = (work, pauses + minutes) if paused else (work + minutes, pauses)
        previous_action, previous_time = action, stamp
    return totals

def plan_confirmed_shift_update(
    punches: list[tuple[str, datetime]], zone: ZoneInfo, month_is_closed: Callable[[str], bool],
) -> dict[date, tuple[int, int]]:
    """Compute an all-or-nothing update plan without writing any records.

    The caller must read the closure state and use the plan under the same
    database writer transaction. Even an event exactly at a month boundary
    counts as touching that month, though it may accrue zero minutes there.
    """
    totals = confirmed_shift_minutes(punches, zone)
    months = {day.strftime("%Y-%m") for day in totals}
    months.update(stamp.astimezone(zone).strftime("%Y-%m") for _, stamp in punches)
    if any(month_is_closed(month) for month in sorted(months)):
        raise ValueError("a month affected by this shift is finalized")
    return totals


def recent_open_shift(
    ordered_punches: list[tuple[str, datetime]], now: datetime,
) -> tuple[tuple[str, datetime], ...] | None:
    """Return one open shift; never guess across an incomplete or stale history."""
    if now.utcoffset() is None or len(ordered_punches) > 1024:
        raise ValueError("invalid shift history")
    if not ordered_punches or ordered_punches[-1][0] == "clock_out":
        return None
    candidate = []
    for action, stamp in reversed(ordered_punches):
        if action == "clock_out":
            break
        candidate.append((action, stamp))
    candidate.reverse()
    if not candidate or candidate[0][0] != "clock_in":
        raise ValueError("missing shift start")
    previous, first = candidate[0]
    if first.utcoffset() is None:
        raise ValueError("clock interval requires explicit UTC offsets")
    end = now.astimezone(timezone.utc)
    last = first.astimezone(timezone.utc)
    if not timedelta() <= end - last <= timedelta(hours=25):
        raise ValueError("open shift requires manual review")
    for action, stamp in candidate[1:]:
        expected = "break_end" if previous == "break_start" else "break_start"
        if action != expected or stamp.utcoffset() is None:
            raise ValueError("invalid shift event")
        utc = stamp.astimezone(timezone.utc)
        if not last <= utc <= end:
            raise ValueError("inconsistent shift history")
        previous, last = action, utc
    return tuple(candidate)

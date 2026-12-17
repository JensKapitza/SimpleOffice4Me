"""Read the current employee's bounded shift, without changing clock events."""
from datetime import datetime, timedelta, timezone

from .db import get_db
from .personnel_shift_slices import recent_open_shift


def lookup_open_shift(employee_id: int, now: datetime) -> tuple[tuple[str, datetime], ...] | None:
    if type(employee_id) is not int or employee_id < 1 or now.utcoffset() is None:
        raise ValueError("invalid employee or clock time")
    end = now.astimezone(timezone.utc)
    lower = (end - timedelta(hours=25)).isoformat(timespec="seconds")
    # Use a strict next-second cutoff. Parse timestamps below as well to
    # preserve exact ordering across UTC representations of the same instant.
    upper = (end + timedelta(seconds=1)).isoformat(timespec="seconds")
    rows = get_db().execute(
        "SELECT id, action, occurred_at FROM employee_punch "
        "WHERE employee_id=? AND occurred_at>=? AND occurred_at<? "
        "ORDER BY occurred_at DESC, id DESC LIMIT 1025",
        (employee_id, lower, upper),
    ).fetchall()
    if len(rows) > 1024:
        raise ValueError("clock history requires manual review")
    events = []
    for row in rows:
        stamp = datetime.fromisoformat(row["occurred_at"].replace("Z", "+00:00"))
        if stamp.utcoffset() is None:
            raise ValueError("invalid clock history")
        stamp = stamp.astimezone(timezone.utc)
        if stamp <= end:
            events.append((stamp, row["id"], row["action"]))
    ordered = [(action, stamp) for stamp, _, action in sorted(events)]
    return recent_open_shift(ordered, end)

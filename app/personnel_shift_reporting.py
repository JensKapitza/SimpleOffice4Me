"""Credit closed punch intervals crossing local midnight without duplicate entries."""

from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .db import get_db
from .personnel_shift_slices import minutes_by_local_date

_CLOSES = {"clock_in": {"break_start", "clock_out"},
           "break_end": {"break_start", "clock_out"}, "break_start": {"break_end"}}


def _boundary_transitions(
    employee_id: int, shown: date, zone: ZoneInfo, through: datetime | None = None,
) -> Iterator[tuple[str, datetime, datetime]]:
    """Yield explicit adjacent transitions associated with a local day boundary."""
    lower = datetime.combine(shown, time.min, zone).astimezone(timezone.utc)
    upper = datetime.combine(shown + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
    for boundary in (lower, upper):
        if through is not None and boundary > through:
            continue
        # The attendance writer uses canonical UTC time with seconds precision.
        cut = boundary.isoformat(timespec="seconds")
        db = get_db()
        before = db.execute(
            "SELECT action, occurred_at FROM employee_punch WHERE employee_id=? AND occurred_at>=? "
            "AND occurred_at<? ORDER BY occurred_at DESC, id DESC LIMIT 1",
            (employee_id, (boundary - timedelta(hours=25)).isoformat(timespec="seconds"), cut),
        ).fetchone()
        after = db.execute(
            "SELECT action, occurred_at FROM employee_punch WHERE employee_id=? AND occurred_at>=? "
            "AND occurred_at<=? ORDER BY occurred_at, id LIMIT 1",
            (employee_id, cut, (boundary + timedelta(hours=25)).isoformat(timespec="seconds")),
        ).fetchone()
        if not before or not after or after["action"] not in _CLOSES.get(before["action"], set()):
            continue
        start = datetime.fromisoformat(before["occurred_at"])
        finish = datetime.fromisoformat(after["occurred_at"])
        if start.utcoffset() is None or finish.utcoffset() is None or not (
            start < boundary <= finish and finish - start <= timedelta(hours=25)
        ):
            continue
        # The same interval can span both boundaries on an unusually short day.
        # Its whole contribution was already taken at the first boundary.
        if through is not None and finish > through:
            continue
        if boundary == upper and start < lower:
            continue
        yield before["action"], start, finish


def has_boundary_transition(employee_id: int, shown: date, zone: ZoneInfo) -> bool:
    return next(_boundary_transitions(employee_id, shown, zone), None) is not None


def cross_boundary_minutes(
    employee_id: int, shown: date, zone: ZoneInfo, through: datetime | None = None,
) -> tuple[int, int]:
    """Only add cross-day explicit transitions absent from same-day accounting."""
    work, pauses = 0, 0
    for action, start, finish in _boundary_transitions(employee_id, shown, zone, through):
        minutes = dict(minutes_by_local_date(start, finish, zone)).get(shown, 0)
        if action == "break_start":
            pauses += minutes
        else:
            work += minutes
    return work, pauses

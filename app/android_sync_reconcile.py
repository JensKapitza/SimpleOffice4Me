"""Reconcile supported fields of one explicitly linked record without writing."""
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

Value = str | int | bool | tuple[str, ...] | None
Projection = Mapping[str, Value]


class Decision(Enum):
    IN_SYNC = "in-sync"
    IMPORT = "import"
    EXPORT = "export"
    MERGE = "merge"
    REVIEW = "review"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class FieldConflict:
    field: str
    android: Value
    office: Value


@dataclass(frozen=True, slots=True)
class Reconciliation:
    decision: Decision
    to_office: tuple[tuple[str, Value], ...] = ()
    to_android: tuple[tuple[str, Value], ...] = ()
    conflicts: tuple[FieldConflict, ...] = ()



def birthday_conflict(diff: Reconciliation, android: Projection, office: Projection) -> bool:
    """Only two nonempty dates may be selected, with no other pending changes."""
    return (diff.decision is Decision.REVIEW
            and {key: value for key, value in android.items() if key != "birthday"}
            == {key: value for key, value in office.items() if key != "birthday"}
            and len(diff.conflicts) == 1 and diff.conflicts[0].field == "birthday"
            and bool(diff.conflicts[0].android) and bool(diff.conflicts[0].office))


def _same(left: Value, right: Value) -> bool:
    return type(left) is type(right) and left == right


def _field_value(value):
    return type(value) in (str, int, bool, type(None)) or (
        type(value) is tuple and len(value) <= 8 and all(type(item) is str for item in value)
    )


def reconcile(*, baseline: Projection | None, android: Projection | None, office: Projection | None) -> Reconciliation:
    """An unavailable record is not a deletion; a conflict defers the whole record."""
    if android is not None and office is not None and baseline is not None:
        if set(baseline) != set(android) or not all(_field_value(value) for value in baseline.values()):
            raise ValueError("A complete common field projection is required")
    matcher = None if baseline is None else lambda field, value: _same(value, baseline[field])
    return reconcile_against(android=android, office=office, matches_baseline=matcher)


def reconcile_against(*, android: Projection | None, office: Projection | None,
                      matches_baseline=None) -> Reconciliation:
    """Compare current fields against raw or authenticated last-common state."""
    if android is None or office is None:
        return Reconciliation(Decision.UNAVAILABLE)
    fields = set(android)
    if not fields or set(office) != fields or any(
        not isinstance(key, str) or not key or not _field_value(value)
        for row in (android, office) for key, value in row.items()
    ):
        raise ValueError("A complete common field projection is required")
    to_office, to_android, conflicts = [], [], []
    for field in sorted(fields):
        device_value, office_value = android[field], office[field]
        if _same(device_value, office_value):
            continue
        if matches_baseline is None:
            conflicts.append(FieldConflict(field, device_value, office_value))
        elif matches_baseline(field, office_value):
            to_office.append((field, device_value))
        elif matches_baseline(field, device_value):
            to_android.append((field, office_value))
        else:
            conflicts.append(FieldConflict(field, device_value, office_value))
    if conflicts:
        return Reconciliation(Decision.REVIEW, conflicts=tuple(conflicts))
    decision = (Decision.MERGE if to_office and to_android else Decision.IMPORT if to_office
                else Decision.EXPORT if to_android else Decision.IN_SYNC)
    return Reconciliation(decision, tuple(to_office), tuple(to_android))

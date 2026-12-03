"""Reconcile supported fields of one explicitly linked record without writing."""
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

Value = str | int | bool | None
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


def _same(left: Value, right: Value) -> bool:
    return type(left) is type(right) and left == right


def reconcile(*, baseline: Projection | None, android: Projection | None, office: Projection | None) -> Reconciliation:
    """An unavailable record is not a deletion; a conflict defers the whole record."""
    if android is None or office is None:
        return Reconciliation(Decision.UNAVAILABLE)
    fields = set(android)
    projections = (android, office) if baseline is None else (android, office, baseline)
    if not fields or any(set(row) != fields for row in projections) or any(
        not isinstance(key, str) or not key or type(value) not in (str, int, bool, type(None))
        for row in projections for key, value in row.items()
    ):
        raise ValueError("A complete common field projection is required")
    to_office, to_android, conflicts = [], [], []
    for field in sorted(fields):
        device_value, office_value = android[field], office[field]
        if _same(device_value, office_value):
            continue
        if baseline is None:
            conflicts.append(FieldConflict(field, device_value, office_value))
        elif _same(office_value, baseline[field]):
            to_office.append((field, device_value))
        elif _same(device_value, baseline[field]):
            to_android.append((field, office_value))
        else:
            conflicts.append(FieldConflict(field, device_value, office_value))
    if conflicts:
        return Reconciliation(Decision.REVIEW, conflicts=tuple(conflicts))
    decision = (Decision.MERGE if to_office and to_android else Decision.IMPORT if to_office
                else Decision.EXPORT if to_android else Decision.IN_SYNC)
    return Reconciliation(decision, tuple(to_office), tuple(to_android))

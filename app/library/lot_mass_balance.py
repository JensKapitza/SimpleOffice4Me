"""Pure mass reconciliation and lineage for confirmed inventory workflows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import re
from typing import Iterable

INPUT_SOURCES = {"entered", "weighed", "estimated"}
DIRECT_SOURCES = {"entered", "weighed"}
MAGNITUDE = re.compile(r"[0-9]{1,12}(?:[.,][0-9]{1,3})?\Z")
LOT_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}\Z")
FACTORS = {"g": 1, "kg": 1000}
MAX_BRANCHES = 256
DEFAULT_TOLERANCE_BASIS_POINTS = 400


def _lot_ref(value: str) -> str:
    if not isinstance(value, str) or not LOT_REF.fullmatch(value):
        raise ValueError("Invalid stable lot reference")
    return value


def net_grams(text: str, unit: str) -> int:
    """Do not round off surplus precision or infer weight from a piece count."""
    if unit not in FACTORS or not isinstance(text, str) or not MAGNITUDE.fullmatch(text):
        raise ValueError("Expected a non-negative weight in g or kg")
    grams = Decimal(text.replace(",", ".")) * FACTORS[unit]
    if grams != grams.to_integral_value():
        raise ValueError("Weight must be representable in whole grams")
    return int(grams)


@dataclass(frozen=True)
class Mass:
    grams: int
    provenance: str
    reference: str
    inputs: tuple[str, ...] = ()
    formula: str = ""

    def __post_init__(self):
        if type(self.grams) is not int or not 0 <= self.grams <= 10**15:
            raise ValueError("Invalid mass")
        _lot_ref(self.reference)
        if self.provenance in INPUT_SOURCES:
            if self.inputs or self.formula:
                raise ValueError("A direct input must not claim calculation provenance")
        elif self.provenance != "calculated" or len(self.inputs) < 1:
            raise ValueError("Calculated mass requires traceable inputs")


@dataclass(frozen=True)
class ReceiptVariance:
    expected_grams: int
    received_grams: int | None
    difference_grams: int | None
    within_tolerance: bool | None


def _check_tolerance(value: int) -> None:
    if type(value) is not int or not 0 <= value <= 2000:
        raise ValueError("Tolerance must be between zero and twenty percent")


def _within(received: int, difference: int, tolerance_basis_points: int) -> bool:
    return abs(difference) * 10000 <= received * tolerance_basis_points


def receipt_variance(expected: Mass, delivered: Mass | None, *, tolerance_basis_points: int = DEFAULT_TOLERANCE_BASIS_POINTS) -> ReceiptVariance:
    """Compare ordering and receipt separately from later warehouse handling."""
    _check_tolerance(tolerance_basis_points)
    if expected.grams <= 0:
        raise ValueError("Expected receipt must be positive")
    if delivered is None:
        return ReceiptVariance(expected.grams, None, None, None)
    if expected.reference == delivered.reference:
        raise ValueError("Supply a separate receipt observation")
    difference = expected.grams - delivered.grams
    direct = expected.provenance in DIRECT_SOURCES and delivered.provenance in DIRECT_SOURCES
    return ReceiptVariance(expected.grams, delivered.grams, difference,
                           _within(expected.grams, difference, tolerance_basis_points) if direct else None)


def handling_variance(received: Mass, accounted: Iterable[Mass]) -> ReceiptVariance:
    """Compare a receipt with its current leaf masses, including confirmed departures."""
    masses = tuple(accounted)
    if not masses:
        return ReceiptVariance(received.grams, None, None, None)
    total = sum(mass.grams for mass in masses)
    difference = received.grams - total
    verified = received.provenance in DIRECT_SOURCES and all(mass.provenance in DIRECT_SOURCES for mass in masses)
    return ReceiptVariance(received.grams, total, difference,
                           _within(received.grams, difference, DEFAULT_TOLERANCE_BASIS_POINTS) if verified else None)


@dataclass(frozen=True)
class SplitPreview:
    source: str
    outputs: tuple[tuple[str, Mass | None], ...]
    status: str
    difference_grams: int | None
    within_tolerance: bool | None
    calculation_actor: str
    calculation_time: datetime


def reconcile_split(
    source: str, received: Mass, outputs: Iterable[tuple[str, Mass | None]], *,
    actor: str, at: datetime, tolerance_basis_points: int = 400,
) -> SplitPreview:
    """A residual is provisional; deriving it can never certify conservation."""
    pairs = tuple(outputs)
    _lot_ref(source)
    if not pairs or len(pairs) > MAX_BRANCHES:
        raise ValueError("Invalid number of output lots")
    ids = [_lot_ref(lot) for lot, _ in pairs]
    if len(set(ids)) != len(ids) or source in ids or received.grams <= 0:
        raise ValueError("A split requires distinct lot references and positive received mass")
    if not isinstance(actor, str) or not actor.strip() or len(actor) > 160 or at.utcoffset() is None:
        raise ValueError("An actor and timezone-aware timestamp are required")
    _check_tolerance(tolerance_basis_points)
    known = tuple(mass for _, mass in pairs if mass is not None)
    if len({mass.reference for mass in (received, *known)}) != len(known) + 1:
        raise ValueError("Do not reuse one observation for multiple sides of a balance")
    missing = len(pairs) - len(known)
    difference = received.grams - sum(mass.grams for mass in known)
    direct = received.provenance in DIRECT_SOURCES and all(mass.provenance in DIRECT_SOURCES for mass in known)
    if missing == 1 and direct and difference >= 0:
        residual = Mass(difference, "calculated", next(lot for lot, mass in pairs if mass is None),
                        (received.reference, *(mass.reference for mass in known)), "received − known outputs")
        result = tuple((lot, residual if mass is None else mass) for lot, mass in pairs)
        return SplitPreview(source, result, "calculated_pending_measurement", None, None, actor, at)
    if missing:
        status = "review" if difference < 0 and direct else "incomplete"
        return SplitPreview(source, pairs, status, None, None, actor, at)
    if not direct:
        return SplitPreview(source, pairs, "provisional", difference, None, actor, at)
    within = _within(received.grams, difference, tolerance_basis_points)
    return SplitPreview(source, pairs, "within_tolerance" if within else "review",
                        difference, within, actor, at)


def related_lots(edges: Iterable[tuple[str, str]], seed: str, *, upstream=False) -> tuple[str, ...]:
    """Traverse stable lot identities, not labels, in one direction at a time."""
    seed = _lot_ref(seed)
    graph: dict[str, set[str]] = {}
    for inbound, outbound in edges:
        before, after = _lot_ref(inbound), _lot_ref(outbound)
        left, right = (after, before) if upstream else (before, after)
        graph.setdefault(left, set()).add(right)
    seen, queued = {seed}, [seed]
    while queued:
        next_lot = queued.pop()
        unseen = graph.get(next_lot, set()) - seen
        seen.update(unseen)
        queued.extend(unseen)
    return tuple(sorted(seen - {seed}))

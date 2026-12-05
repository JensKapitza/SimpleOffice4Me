"""Read-only, internal EUR projections for confirmed lot economics.

This module does not post invoices, time entries, cash movements or estimates.
Adapters own authorization and provision the confirmed input snapshots.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum
from collections.abc import Iterable


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise ValueError("A stable internal identifier is required")
    return value


@dataclass(frozen=True, slots=True)
class Eur:
    """An exact amount in EUR cents; no floating-point or exchange conversion."""

    cents: int

    def __post_init__(self) -> None:
        if type(self.cents) is not int:
            raise TypeError("EUR cents must be integers")

    def __add__(self, other: Eur) -> Eur:
        if not isinstance(other, Eur):
            return NotImplemented
        return Eur(self.cents + other.cents)

    def __sub__(self, other: Eur) -> Eur:
        if not isinstance(other, Eur):
            return NotImplemented
        return Eur(self.cents - other.cents)


_RecipientRow = tuple[str, str, list[Eur | None]]


def invoice_comparison_by_recipient(columns: list[list[tuple[str, str, Eur]]]) -> list[_RecipientRow]:
    """Group already verified positions by exact contact and frozen invoice name."""
    grouped = {}
    for column, positions in enumerate(columns):
        for contact_id, buyer_name, amount in positions:
            values = grouped.setdefault((contact_id, buyer_name), [None] * len(columns))
            previous = values[column]
            values[column] = amount if previous is None else previous + amount
    return [
        (contact_id, buyer_name, values)
        for (contact_id, buyer_name), values in sorted(
            grouped.items(), key=lambda row: (row[0][1].casefold(), row[0][0], row[0][1])
        )
    ]


def combine_recipient_aliases(rows: list[_RecipientRow]) -> list[_RecipientRow]:
    """Combine historic names by immutable contact ID, never by display name."""
    grouped = {}
    for contact_id, buyer_name, amounts in rows:
        names, subtotal = grouped.setdefault(contact_id, (set(), [None] * len(amounts)))
        if buyer_name:
            names.add(buyer_name)
        for column, amount in enumerate(amounts):
            if amount is not None:
                subtotal[column] = amount if subtotal[column] is None else subtotal[column] + amount
    combined = [
        (contact_id, " / ".join(sorted(names, key=lambda x: (x.casefold(), x))), amounts)
        for contact_id, (names, amounts) in grouped.items()
    ]
    return sorted(combined, key=lambda row: (row[1].casefold(), row[0]))


def _invoice_day(value: str) -> date:
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("Invalid invoice date")
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError("Invalid invoice date")
    return day


def invoice_date_range(start: str, end: str) -> tuple[date | None, date | None]:
    first, last = _invoice_day(start) if start else None, _invoice_day(end) if end else None
    if first is not None and last is not None and first > last:
        raise ValueError("Reversed invoice date range")
    return first, last


def invoice_date_in_range(value: str, bounds: tuple[date | None, date | None]) -> bool:
    first, last = bounds
    if first is None and last is None:
        return True
    try:
        day = _invoice_day(value)
    except ValueError:
        return False
    return (first is None or day >= first) and (last is None or day <= last)


def filter_invoice_recipients(
    rows: list[_RecipientRow], query: str, *, limit: int = 50,
) -> tuple[list[_RecipientRow], bool]:
    """Filter verified grouped rows before applying the display limit."""
    needle = query.casefold()
    matches = [
        row for row in rows
        if not needle or needle in row[1].casefold() or needle == row[0].casefold()
    ]
    return matches[:limit], len(matches) > limit


def evidence_state(amount: Eur | None, *, needs_review: bool) -> str:
    """A changed link is not the same as absent evidence or recorded zero."""
    if needs_review:
        return "review"
    return "missing" if amount is None else "confirmed"


def recycler_evidence_subtotal(proceeds: Eur | None, costs: Eur | None, labor: Eur | None) -> Eur | None:
    """Separate evidence subtotal, not margin, payment or a sum with sales."""
    if proceeds is None or costs is None or labor is None:
        return None
    return proceeds - costs - labor


class Component(Enum):
    REVENUE = "revenue"
    CREDIT = "credit"
    DIRECT = "direct_cost"
    PROCUREMENT = "procurement_cost"
    OVERHEAD = "overhead_cost"
    LABOR = "labor_cost"


@dataclass(frozen=True, slots=True)
class BookedWork:
    """Confirmed minutes and the rate captured at the time of the booking."""

    minutes: int | None
    hourly_rate: Eur | None

    def __post_init__(self) -> None:
        if self.minutes is not None and (type(self.minutes) is not int or self.minutes < 0):
            raise ValueError("Booked minutes must be a non-negative integer")
        if self.hourly_rate is not None:
            _nonnegative(self.hourly_rate)

    def cost(self) -> Eur | None:
        if self.minutes is None or self.hourly_rate is None:
            return None
        # Round half up once per booking, not via a floating-point hourly fraction.
        return Eur((self.minutes * self.hourly_rate.cents + 30) // 60)


def _nonnegative(amount: Eur) -> None:
    if not isinstance(amount, Eur) or amount.cents < 0:
        raise ValueError("Entry amounts must be non-negative EUR; the component determines the sign")


@dataclass(frozen=True, slots=True, kw_only=True)
class Booking:
    booking_id: str
    component: Component
    amount: Eur | None = None
    work: BookedWork | None = None

    def __post_init__(self) -> None:
        _identifier(self.booking_id)
        if not isinstance(self.component, Component):
            raise ValueError("Unknown economic component")
        if self.component == Component.LABOR:
            if self.amount is not None or not isinstance(self.work, BookedWork):
                raise ValueError("Labor requires a minutes and hourly-rate snapshot")
        elif self.work is not None:
            raise ValueError("Time snapshots only belong to labor bookings")
        if self.amount is not None:
            _nonnegative(self.amount)

    def value(self) -> Eur | None:
        return self.work.cost() if self.work is not None else self.amount


@dataclass(frozen=True, slots=True)
class HistoricalMargin:
    revenue: Eur
    credits: Eur
    direct: Eur
    procurement: Eur
    overhead: Eur
    labor: Eur
    missing_booking_ids: tuple[str, ...]
    sources_complete: bool

    @property
    def known_net_revenue(self) -> Eur:
        return self.revenue - self.credits

    @property
    def known_subtotal(self) -> Eur:
        return self.known_net_revenue - self.direct - self.procurement - self.overhead - self.labor

    @property
    def margin(self) -> Eur | None:
        if not self.sources_complete or self.missing_booking_ids:
            return None
        return self.known_subtotal


def historical_margin(bookings: Iterable[Booking], *, sources_complete: bool) -> HistoricalMargin:
    """Summarize one authorized, already scoped lot or route.

    A caller must explicitly attest that input sources are complete. A missing
    amount and an explicit recorded zero have different meanings. Abort instead
    of double-counting a repeated booking ID (e.g. joined invoice and ledger rows).
    """
    if type(sources_complete) is not bool:
        raise TypeError("Source completeness must be explicit")
    totals = dict.fromkeys(Component, Eur(0))
    missing, seen = [], set()
    for booking in bookings:
        if booking.booking_id in seen:
            raise ValueError("Duplicate economic booking")
        seen.add(booking.booking_id)
        amount = booking.value()
        if amount is None:
            missing.append(booking.booking_id)
        else:
            totals[booking.component] += amount
    return HistoricalMargin(
        totals[Component.REVENUE], totals[Component.CREDIT], totals[Component.DIRECT],
        totals[Component.PROCUREMENT], totals[Component.OVERHEAD], totals[Component.LABOR],
        tuple(missing), sources_complete,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class Scenario:
    """An estimate, not a booking. Only amounts affected by this decision."""

    label: str
    future_revenue: Eur | None
    future_credits: Eur | None
    avoidable_costs: Eur | None
    future_work: BookedWork

    def __post_init__(self) -> None:
        _identifier(self.label)
        for amount in (self.future_revenue, self.future_credits, self.avoidable_costs):
            if amount is not None:
                _nonnegative(amount)
        if not isinstance(self.future_work, BookedWork):
            raise ValueError("Estimated minutes and internal hourly rate are required")

    def contribution_before_labor(self) -> Eur | None:
        if self.future_revenue is None or self.future_credits is None or self.avoidable_costs is None:
            return None
        return self.future_revenue - self.future_credits - self.avoidable_costs

    def contribution(self) -> Eur | None:
        before_work = self.contribution_before_labor()
        # Explicitly zero work costs nothing without assuming a rate for later work.
        labor = Eur(0) if self.future_work.minutes == 0 else self.future_work.cost()
        if before_work is None or labor is None:
            return None
        return before_work - labor


class WorkLimitState(str, Enum):
    UNKNOWN = "unknown"
    ALTERNATIVE_AHEAD = "alternative-ahead"
    TIME_INDEPENDENT = "time-independent"
    BOUNDED = "bounded"


@dataclass(frozen=True, slots=True)
class WorkLimit:
    state: WorkLimitState
    max_minutes: int | None = None
    tied_at_limit: bool = False


def _work_limit(current: Scenario, alternative_contribution: Eur | None) -> WorkLimit:
    """Vary only the minutes still to work on the current route; keep Plan B fixed."""
    before_work = current.contribution_before_labor()
    if before_work is None or alternative_contribution is None:
        return WorkLimit(WorkLimitState.UNKNOWN)
    headroom = (before_work - alternative_contribution).cents
    if headroom < 0:
        return WorkLimit(WorkLimitState.ALTERNATIVE_AHEAD)
    rate = current.future_work.hourly_rate
    if rate is None:
        return WorkLimit(WorkLimitState.UNKNOWN)
    if rate.cents == 0:
        return WorkLimit(WorkLimitState.TIME_INDEPENDENT, tied_at_limit=headroom == 0)
    # Round half up as BookedWork does: floor((minutes * rate + 30) / 60) <= headroom.
    maximum = (60 * headroom + 29) // rate.cents
    return WorkLimit(WorkLimitState.BOUNDED, maximum,
                     tied_at_limit=(maximum * rate.cents + 30) // 60 == headroom)


@dataclass(frozen=True, slots=True)
class ScenarioComparison:
    current_label: str
    alternative_label: str
    current_contribution: Eur | None
    alternative_contribution: Eur | None
    shared_sunk_cost_excluded: Eur | None
    current_work_limit: WorkLimit

    @property
    def alternative_difference(self) -> Eur | None:
        if self.alternative_contribution is None or self.current_contribution is None:
            return None
        return self.alternative_contribution - self.current_contribution


def compare_scenarios(
    current: Scenario, alternative: Scenario, *, shared_sunk_cost: Eur | None,
) -> ScenarioComparison:
    """Compare only future contributions. Echo sunk cost for disclosure only."""
    if shared_sunk_cost is not None:
        _nonnegative(shared_sunk_cost)
    alternative_contribution = alternative.contribution()
    return ScenarioComparison(
        current.label, alternative.label, current.contribution(), alternative_contribution, shared_sunk_cost,
        _work_limit(current, alternative_contribution),
    )

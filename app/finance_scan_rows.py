"""Decode draft rows from a configured bank statement layout, without writing."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
import math
import re

from .finance_scan_layout import LayoutRow, LayoutWord

_FIELDS = frozenset({"date", "number", "counterparty", "counterparty_account", "purpose", "party_and_purpose",
                     "amount", "debit", "credit", "balance"})
_AMOUNT = re.compile(r"([+\-−]?)([0-9]{1,9}|[0-9]{1,3}(?:\.[0-9]{3}){1,2}),([0-9]{2})")


@dataclass(frozen=True)
class RowEvidence:
    source: str
    page: int
    row_number: int
    bounds: tuple[float, float, float, float]
    raw_text: str


@dataclass(frozen=True)
class StatementRowDraft:
    cells: dict[str, str]
    booking_date: str | None
    amount_cents: int | None
    balance_cents: int | None
    evidence: tuple[RowEvidence, ...]
    warnings: tuple[str, ...]


def parse_scan_cents(raw: str) -> int:
    """Parse an explicit German amount. Do not strip punctuation or round."""
    match = _AMOUNT.fullmatch(raw.strip())
    if not match:
        raise ValueError("ambiguous shown amount")
    sign, whole, cents = match.groups()
    amount = int(whole.replace(".", "")) * 100 + int(cents)
    return -amount if sign in {"-", "−"} else amount


def _configuration(columns: Mapping[str, tuple[float, float]], top: float, bottom: float) -> None:
    if (not 0 <= top < bottom <= 1 or not set(columns) <= _FIELDS or "date" not in columns
            or ("amount" in columns and ({"debit", "credit"} & columns.keys()))
            or ("amount" not in columns and not {"debit", "credit"} <= columns.keys())
            or ("party_and_purpose" in columns and ({"counterparty", "purpose"} & columns.keys()))):
        raise ValueError("invalid statement column configuration")
    ordered = []
    for left, right in columns.values():
        if not (math.isfinite(left) and math.isfinite(right) and 0 <= left < right <= 1):
            raise ValueError("invalid statement column boundary")
        ordered.append((left, right))
    ordered.sort()
    if any(right > next_left for (_, right), (next_left, _) in zip(ordered, ordered[1:])):
        raise ValueError("overlapping statement columns")


def _amount(cells: Mapping[str, str], columns: Mapping[str, tuple[float, float]]) -> int:
    if "amount" in columns:
        return parse_scan_cents(cells.get("amount", ""))
    debit, credit = cells.get("debit", ""), cells.get("credit", "")
    if bool(debit) == bool(credit):
        raise ValueError("missing or ambiguous amount column")
    if debit:
        if debit.startswith("+"):
            raise ValueError("unexpected sign for debit")
        return -abs(parse_scan_cents(debit))
    if credit.startswith(("-", "−")):
        raise ValueError("unexpected sign for credit")
    return parse_scan_cents(credit)


def _can_continue(draft: StatementRowDraft) -> bool:
    if draft.amount_cents is None:
        return False
    if not draft.warnings:
        return draft.booking_date is not None
    if draft.warnings != ("invalid_date",):
        return False
    shown = draft.cells.get("date", "")
    match = re.fullmatch(r"([0-9]{2})\.([0-9]{2})\.?", shown)
    if not match:
        return False
    day, month = map(int, match.groups())
    try:
        # Validate only the displayed day/month, allowing Feb 29. No year is returned.
        date(2000, month, day)
    except ValueError:
        return False
    return True


def _date(value: str) -> str:
    if not re.fullmatch(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}", value):
        raise ValueError("ambiguous date")
    day, month, year = map(int, value.split("."))
    return date(year, month, day).isoformat()


def _evidence(row: LayoutRow, number: int) -> RowEvidence:
    return RowEvidence(
        row.source, row.page, number,
        (min(w.x for w in row.words), min(w.y for w in row.words),
         min(1.0, max(w.x + w.width for w in row.words)),
         min(1.0, max(w.y + w.height for w in row.words))),
        row.text,
    )


def nearby_continuation(
    previous: tuple[float, float, float, float], current: tuple[float, float, float, float],
) -> bool:
    """Only join a physically adjacent line, never a distant footer in the same column."""
    height = min(previous[3] - previous[1], current[3] - current[1])
    gap = current[1] - previous[3]
    return height > 0 and -0.5 * height <= gap <= min(0.026, 1.65 * height)


def parse_statement_rows(
    rows: Sequence[LayoutRow], columns: Mapping[str, tuple[float, float]], *,
    top: float, bottom: float,
) -> tuple[StatementRowDraft, ...]:
    """Decode columns in one page's selected booking area; leave unrecognized rows visible."""
    _configuration(columns, top, bottom)
    if len({(row.page, row.source) for row in rows}) > 1:
        raise ValueError("expected one statement page and source")
    drafts: list[StatementRowDraft] = []
    for number, row in enumerate(rows, start=1):
        if not row.words or not top <= min(w.y for w in row.words) < bottom:
            continue
        grouped: dict[str, list[LayoutWord]] = {}
        unassigned = False
        for word in row.words:
            matches = [field for field, (left, right) in columns.items() if left <= word.x < right]
            if not matches:
                unassigned = True
                continue
            grouped.setdefault(matches[0], []).append(word)
        cells = {field: " ".join(w.text for w in words) for field, words in grouped.items()}
        evidence = _evidence(row, number)
        continuation = cells.get("purpose", cells.get("party_and_purpose", ""))
        if (not unassigned and set(cells) in ({"purpose"}, {"party_and_purpose"}) and drafts
                and _can_continue(drafts[-1])
                and nearby_continuation(drafts[-1].evidence[-1].bounds, evidence.bounds)):
            previous = drafts[-1]
            new_cells = dict(previous.cells)
            new_cells["purpose"] = " ".join(filter(None, (new_cells.get("purpose"), continuation)))
            drafts[-1] = StatementRowDraft(new_cells, previous.booking_date, previous.amount_cents,
                                          previous.balance_cents, (*previous.evidence, evidence), previous.warnings)
            continue
        warnings = ["unmapped_word"] if unassigned else []
        if "party_and_purpose" in cells and cells.get("date"):
            party, _, purpose = cells["party_and_purpose"].partition(" / ")
            if party and purpose:
                cells["counterparty"], cells["purpose"] = party, purpose
            else:
                warnings.append("unsplit_party_purpose")
        booking_date = None
        amount = balance = None
        try:
            booking_date = _date(cells.get("date", ""))
        except ValueError:
            warnings.append("invalid_date")
        try:
            amount = _amount(cells, columns)
        except ValueError:
            warnings.append("invalid_amount")
        if "balance" in cells:
            try:
                balance = parse_scan_cents(cells["balance"])
            except ValueError:
                warnings.append("invalid_balance")
        drafts.append(StatementRowDraft(cells, booking_date, amount, balance, (evidence,), tuple(warnings)))
    return tuple(drafts)

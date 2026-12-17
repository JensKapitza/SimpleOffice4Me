"""Local, read-only checks on structured bank-statement scan evidence."""

from dataclasses import dataclass
import re
from collections.abc import Sequence

MAX_PAGES = 100
_LABEL = r"(?:seite|blatt|page)"
_FOLIO = re.compile(
    rf"(?:{_LABEL}\s+)?([0-9]{{1,3}})\s*(?:/|von|of)\s*([0-9]{{1,3}})",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class Folio:
    number: int
    total: int


@dataclass(frozen=True)
class ScanPage:
    # Each nonempty key is an already verified account/statement/period/currency identity.
    statement_key: tuple[str, str, str, str] | None
    folio: Folio | None
    # None means recognition is incomplete, not that the page has no bookings.
    amounts_cents: tuple[int, ...] | None = None
    opening_cents: int | None = None
    closing_cents: int | None = None


@dataclass(frozen=True)
class ScanCheck:
    page_status: str
    ordered_indices: tuple[int, ...] = ()
    missing_pages: tuple[int, ...] = ()
    balance_status: str = "unchecked"


def read_folio(edge_lines: Sequence[str]) -> Folio | None:
    """Recognize standalone folios from layout-selected header/footer lines only."""
    found: set[Folio] = set()
    for line in edge_lines:
        value = line.strip()
        marker = _FOLIO.fullmatch(value) if len(value) <= 64 else None
        if marker is None:
            continue
        number, total = map(int, marker.groups())
        if not 1 <= number <= total <= MAX_PAGES:
            raise ValueError("invalid statement folio")
        found.add(Folio(number, total))
    if len(found) > 1:
        raise ValueError("conflicting statement folios")
    return next(iter(found), None)


def inspect_scan(pages: Sequence[ScanPage]) -> ScanCheck:
    """Check one candidate statement without writing or inferring absent evidence."""
    if not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError("invalid statement page count")
    keys = {page.statement_key for page in pages}
    if len(keys - {None}) > 1:
        return ScanCheck("mixed_statements")
    if None in keys or any(not part for key in keys if key is not None for part in key):
        return ScanCheck("unconfirmed_statement")
    folios = [(index, page.folio) for index, page in enumerate(pages) if page.folio is not None]
    if any(not 1 <= f.number <= f.total <= MAX_PAGES for _, f in folios):
        return ScanCheck("conflicting_folios")
    totals = {f.total for _, f in folios}
    numbers = {f.number for _, f in folios}
    if len(totals) > 1 or len(numbers) != len(folios):
        return ScanCheck("conflicting_folios")
    if len(folios) != len(pages):
        return ScanCheck("unknown")
    missing = tuple(sorted(set(range(1, totals.pop() + 1)) - numbers))
    indices = tuple(index for index, _ in sorted(folios, key=lambda row: row[1].number))
    if missing:
        return ScanCheck("missing", indices, missing)
    ordered = [pages[index] for index in indices]
    running = None
    mismatch = False
    for p in ordered:
        if p.opening_cents is not None:
            mismatch |= running is not None and running != p.opening_cents
            running = p.opening_cents
        if p.amounts_cents is None:
            running = None
        elif running is not None:
            running += sum(p.amounts_cents)
        if p.closing_cents is not None:
            mismatch |= running is not None and running != p.closing_cents
            running = p.closing_cents
    if mismatch:
        return ScanCheck("complete", indices, balance_status="mismatch")
    first, last = ordered[0], ordered[-1]
    if (first.opening_cents is None or last.closing_cents is None
            or any(p.amounts_cents is None for p in ordered)):
        return ScanCheck("complete", indices)
    balance = first.opening_cents + sum(sum(p.amounts_cents or ()) for p in ordered)
    status = "balanced" if balance == last.closing_cents else "mismatch"
    return ScanCheck("complete", indices, balance_status=status)

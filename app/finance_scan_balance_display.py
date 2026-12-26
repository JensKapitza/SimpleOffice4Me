"""Read one explicitly labelled balance from a configured region without confirming it."""

from dataclasses import dataclass
import re

from .finance_scan_layout import crop_rows
from .finance_scan_rows import parse_scan_cents

_LABELS = {
    "opening": re.compile(r"(?:anfangssaldo|alter saldo|saldo vortrag)\s*:?\s+(.+)", re.I),
    "closing": re.compile(r"(?:endsaldo|neuer saldo|schlussaldo|schlusssaldo)\s*:?\s+(.+)", re.I),
}
_CURRENCY = re.compile(r"(.+?)\s+([A-Z]{3}|€)")


@dataclass(frozen=True)
class ShownBalance:
    cents: int
    currency: str
    source: str
    page: int
    line: int


def shown_balance(rows, bounds, role: str) -> ShownBalance | None:
    if role not in _LABELS:
        return None
    left, top, right, bottom = bounds
    found = None
    for line, original in enumerate(rows, start=1):
        clipped = crop_rows((original,), left=left, top=top, right=right, bottom=bottom)
        if not clipped:
            continue
        row = clipped[0]
        text = row.text.strip()
        match = _LABELS[role].fullmatch(text) if len(text) <= 120 else None
        if not match:
            continue
        if found is not None:
            return None
        value = match[1]
        suffix = _CURRENCY.fullmatch(value)
        currency = ""
        if suffix:
            value, currency = suffix.groups()
            currency = "EUR" if currency == "€" else currency
        try:
            cents = parse_scan_cents(value)
        except ValueError:
            return None
        found = ShownBalance(cents, currency, row.source, row.page, line)
    return found

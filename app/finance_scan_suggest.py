"""Conservative, editable region suggestions from a single local sample page."""

from collections.abc import Sequence
from dataclasses import dataclass
import re

from .finance_scan_layout import LayoutRow, LayoutWord
from .finance_scan_rows import nearby_continuation, parse_scan_cents
from .finance_statement_scan import read_folio

_DATE = re.compile(r"[0-9]{2}\.[0-9]{2}\.[0-9]{4}")
_STRUCTURE_LABELS = {
    "identity": re.compile(r"^(?:konto\s+|iban\b|auszug(?:snummer)?\s+|beleg-nr\.)", re.I),
    "balance": re.compile(r"^(?:anfangssaldo|endsaldo|neuer saldo|zwischensaldo|saldovortrag|vortrag|übertrag|uebertrag|saldo)\b", re.I),
}


@dataclass(frozen=True)
class RegionSuggestion:
    kind: str
    page: int
    source: str
    row_numbers: tuple[int, ...]
    bounds: tuple[float, float, float, float]
    line_bounds: tuple[tuple[float, float, float, float], ...]


def _box(words: Sequence[LayoutWord]) -> tuple[float, float, float, float]:
    return (
        min(w.x for w in words), min(w.y for w in words),
        min(1.0, max(w.x + w.width for w in words)),
        min(1.0, max(w.y + w.height for w in words)),
    )


def _region(kind: str, chunks: Sequence[tuple[int, LayoutRow, tuple[LayoutWord, ...]]]) -> RegionSuggestion:
    words = [word for _, _, subset in chunks for word in subset]
    return RegionSuggestion(kind, chunks[0][1].page, chunks[0][1].source,
                            tuple(number for number, _, _ in chunks), _box(words),
                            tuple(_box(subset) for _, _, subset in chunks))


def _amount_word(word: LayoutWord) -> bool:
    try:
        parse_scan_cents(word.text)
    except ValueError:
        return False
    return True


def _edge_folios(row: LayoutRow) -> list[tuple[LayoutWord, ...]]:
    if min(w.y for w in row.words) > .22 and max(w.y for w in row.words) < .78:
        return []
    found: list[tuple[LayoutWord, ...]] = []
    consumed = 0
    for i, word in enumerate(row.words):
        if i < consumed:
            continue
        labeled = re.fullmatch(r"seite|blatt|page|[0-9]{1,3}/[0-9]{1,3}", word.text, re.I)
        bare = (re.fullmatch(r"[0-9]{1,3}", word.text)
                and i + 1 < len(row.words) and row.words[i + 1].text == "/")
        if not (labeled or bare):
            continue
        for stop in range(i + 1, min(len(row.words), i + 4) + 1):
            subset = row.words[i:stop]
            try:
                folio = read_folio([" ".join(w.text for w in subset)])
            except ValueError:
                break
            if folio is not None:
                found.append(subset)
                consumed = stop
                break
    return found


def propose_statement_regions(rows: Sequence[LayoutRow]) -> tuple[RegionSuggestion, ...]:
    """Only suggest regions; no user input, source data, accounts or records are changed."""
    if len({(row.page, row.source) for row in rows}) > 1:
        raise ValueError("expected one statement page and source")
    groups: list[list[tuple[int, LayoutRow, tuple[LayoutWord, ...]]]] = []
    regions: list[RegionSuggestion] = []
    continuation_open = False
    for number, row in enumerate(rows, start=1):
        if not row.words:
            continue
        unit = (number, row, row.words)
        markers = _edge_folios(row)
        labels = [kind for kind, prefix in _STRUCTURE_LABELS.items() if prefix.search(row.text)]
        if markers or labels:
            regions.extend(_region("folio", [(number, row, mark)]) for mark in markers)
            regions.extend(_region(kind, [unit]) for kind in labels)
            continuation_open = False
        elif _DATE.fullmatch(row.words[0].text) and _amount_word(row.words[-1]):
            groups.append([unit])
            continuation_open = True
        elif continuation_open and groups:
            last = groups[-1][-1][1]
            booking = groups[-1][0][1]
            if (booking.words[0].x + booking.words[0].width < row.words[0].x
                    and row.words[-1].x < booking.words[-1].x
                    and not any(_amount_word(w) for w in row.words)
                    and nearby_continuation(_box(last.words), _box(row.words))):
                groups[-1].append(unit)
            else:
                continuation_open = False
    if groups:
        regions.append(_region("booking_table", [chunk for group in groups for chunk in group]))
        regions.extend(_region("booking_group", group) for group in groups)
    return tuple(regions)

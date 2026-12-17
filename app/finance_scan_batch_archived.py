"""Combine explicitly selected saved statement pages in a read-only draft."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import re

from .finance_scan_archived_source import ScanSource, read_archived_statement_layout
from .finance_scan_balance_display import shown_balance
from .finance_scan_batch_preview import BalanceEvidence, BatchCheck, BatchPage, inspect_scan_batch
from .finance_scan_layout import crop_rows
from .finance_scan_rows import parse_statement_rows
from .finance_statement_scan import ScanPage, read_folio
from .private_read_aloud import ReadAloudError
from .v2.contracts import StoragePort

MAX_ARCHIVE_PREVIEW_PAGES = 4
_Rect = tuple[float, float, float, float]



def _read_saldo(rows, source: ScanSource, region: _Rect | None, role: str,
                currency: str | None) -> BalanceEvidence | None:
    if region is None:
        return None
    match = shown_balance(rows, region, role)
    if match is None or match.page != source.physical_page or (match.currency and match.currency != currency):
        return None
    left, top, right, bottom = region
    clipped = crop_rows((rows[match.line - 1],), left=left, top=top, right=right, bottom=bottom)
    if not clipped:
        return None
    return BalanceEvidence(source, role, match.cents, match.source, clipped[0].text.strip(), match.line)


@dataclass(frozen=True)
class AuthorizedScanPage:
    document: dict
    source: ScanSource
    statement_key: tuple[str, str, str, str] | None = None


def preview_archived_batch(
    storage: StoragePort,
    pages: Sequence[AuthorizedScanPage],
    *,
    columns: Mapping[str, tuple[float, float]],
    booking_band: tuple[float, float],
    folio_region: tuple[float, float, float, float],
    language: str,
    opening_region: _Rect | None = None,
    closing_region: _Rect | None = None,
) -> BatchCheck:
    """Call only after authorizing and revision-binding every document and the profile."""
    if not 1 <= len(pages) <= MAX_ARCHIVE_PREVIEW_PAGES:
        raise ValueError("invalid archive review size")
    top, bottom = booking_band
    parse_statement_rows((), columns, top=top, bottom=bottom)
    for label, region in (("folio", folio_region), ("opening", opening_region), ("closing", closing_region)):
        if region is None:
            continue
        left, rt, right, rb = region
        if not (rb <= top or rt >= bottom):
            raise ValueError(f"{label} region overlaps booking area")
        crop_rows((), left=left, top=rt, right=right, bottom=rb)
    left, ft, right, fb = folio_region

    seen: set[ScanSource] = set()
    revisions: dict[str, str] = {}
    for page in pages:
        source = page.source
        key = page.statement_key
        if key is not None and (
            type(key) is not tuple or len(key) != 4
            or any(type(part) is not str or not part or len(part) > 128 or part.strip() != part for part in key)
            or re.fullmatch(r"[A-Z]{3}", key[3], re.ASCII) is None
        ):
            raise ValueError("invalid confirmed statement identity")
        if source in seen:
            raise ValueError("duplicate physical source")
        seen.add(source)
        if revisions.setdefault(source.document_id, source.revision_sha256) != source.revision_sha256:
            raise ValueError("conflicting revisions for one statement document")
        if page.document.get("document_id") != source.document_id:
            raise ReadAloudError("document_unavailable", 404)
        if page.document.get("sha256") != source.revision_sha256:
            raise ReadAloudError("document_changed", 409)

    results = []
    for page in pages:
        layout = read_archived_statement_layout(storage, page.document, page.source, language=language)
        folio_words = crop_rows(layout.rows, left=left, top=ft, right=right, bottom=fb)
        try:
            folio = read_folio(tuple(row.text for row in folio_words))
        except ValueError:
            folio, folio_conflict = None, True
        else:
            folio_conflict = False
        rows = parse_statement_rows(layout.rows, columns, top=top, bottom=bottom)
        currency = page.statement_key[3] if page.statement_key else None
        opening = _read_saldo(layout.rows, layout.source, opening_region, "opening", currency)
        closing = _read_saldo(layout.rows, layout.source, closing_region, "closing", currency)
        scan = ScanPage(page.statement_key, folio, opening_cents=opening.cents if opening else None,
                        closing_cents=closing.cents if closing else None)
        results.append(BatchPage(layout.source, scan, rows,
                                 balances=tuple(value for value in (opening, closing) if value is not None),
                                 folio_conflict=folio_conflict))
    return inspect_scan_batch(results)

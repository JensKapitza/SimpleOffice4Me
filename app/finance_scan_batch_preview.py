"""Read-only aggregation of already authorized local statement evidence."""

from dataclasses import dataclass, replace
from collections.abc import Sequence

from .finance_scan_archived_source import ScanSource
from .finance_scan_rows import StatementRowDraft
from .finance_statement_scan import MAX_PAGES, ScanCheck, ScanPage, inspect_scan

@dataclass(frozen=True)
class BalanceEvidence:
    source: ScanSource
    kind: str
    cents: int
    source_kind: str
    raw_text: str
    row_number: int


@dataclass(frozen=True)
class BatchPage:
    source: ScanSource
    scan: ScanPage
    rows: tuple[StatementRowDraft, ...]
    confirmed_complete: bool = False
    balances: tuple[BalanceEvidence, ...] = ()
    folio_conflict: bool = False


@dataclass(frozen=True)
class BatchCheck:
    scan: ScanCheck
    pages: tuple[BatchPage, ...]


def inspect_scan_batch(pages: Sequence[BatchPage]) -> BatchCheck:
    """Keep row provenance distinct; never infer review from a matching saldo."""
    if not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError("invalid statement batch size")
    sources = {p.source for p in pages}
    if len(sources) != len(pages):
        raise ValueError("duplicate physical source")
    revisions: dict[str, str] = {}
    for page in pages:
        previous_revision = revisions.setdefault(page.source.document_id, page.source.revision_sha256)
        if previous_revision != page.source.revision_sha256:
            raise ValueError("conflicting revisions for one statement document")
        if any(balance.source != page.source for balance in page.balances):
            raise ValueError("balance does not belong to its physical source page")
        if any(not row.evidence or any(e.page != page.source.physical_page for e in row.evidence)
               for row in page.rows):
            raise ValueError("row does not belong to its physical source page")
    previews = []
    for page in pages:
        amounts = None
        if page.confirmed_complete and all(
            row.amount_cents is not None and not row.warnings for row in page.rows
        ):
            amounts = tuple(row.amount_cents for row in page.rows)
        previews.append(replace(page.scan, amounts_cents=amounts))
    result = inspect_scan(previews)
    if (result.page_status not in {"mixed_statements", "unconfirmed_statement"}
            and any(page.folio_conflict for page in pages)):
        result = ScanCheck("conflicting_folios")
    ordered = tuple(pages[index] for index in result.ordered_indices) if result.ordered_indices else tuple(pages)
    return BatchCheck(result, ordered)

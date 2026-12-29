"""Bounded identity of a complete set of separate one-page statement PDFs."""

from .finance_scan_batch_archived import MAX_ARCHIVE_PREVIEW_PAGES
from .finance_scan_evidence_links import _hash, _row_signature
from .finance_scan_sample import SCAN_SAMPLE_LIMIT_BYTES
from .reader_speech_text import pdf_page_count, staged_speech_pdf


def verify_single_originals(storage, pages):
    """No multi-page PDF support is implied by a printed folio."""
    for page in pages:
        with staged_speech_pdf(storage, page.document, SCAN_SAMPLE_LIMIT_BYTES) as source:
            if pdf_page_count(source) != 1:
                raise ValueError("single page required")


def batch_review_digest(result, sources, revision, language):
    """Bind all exact selected sources and recognized evidence, not just one row."""
    if (not 2 <= len(sources) <= MAX_ARCHIVE_PREVIEW_PAGES
            or len({source.document_id for source in sources}) != len(sources)
            or any(source.physical_page != 1 for source in sources)
            or len(result.pages) != len(sources)
            or {page.source for page in result.pages} != set(sources)
            or result.scan.page_status != "complete"
            or result.scan.missing_pages or result.scan.balance_status == "mismatch"):
        raise ValueError("complete separate statement pages required")
    pages = []
    for position, page in enumerate(result.pages, 1):
        scan = page.scan
        if (scan.folio is None or scan.folio.number != position or scan.folio.total != len(sources)
                or page.folio_conflict):
            raise ValueError("complete printed page markers required")
        signatures = [_row_signature(row, page.source) for row in page.rows]
        numbers = [number for _, row_numbers in signatures for number in row_numbers]
        if len(set(numbers)) != len(numbers):
            raise ValueError("ambiguous physical scan rows")
        balances = [(balance.kind, balance.cents, balance.source_kind,
                     balance.raw_text, balance.row_number) for balance in page.balances]
        pages.append((page.source.document_id, page.source.revision_sha256, page.source.physical_page,
                      scan.statement_key, scan.folio.number, scan.folio.total, scan.opening_cents,
                      scan.closing_cents, signatures, balances))
    return _hash(("separate-single-page-batch-v1", tuple((source.document_id, source.revision_sha256,
                  source.physical_page) for source in sources), revision.version, revision.digest, language,
                  result.scan.balance_status, pages))

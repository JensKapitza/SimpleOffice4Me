"""Read one explicitly selected revision of an already authorized PDF."""

from contextlib import contextmanager
from dataclasses import dataclass
import re

from .finance_statement_scan import MAX_PAGES
from .finance_scan_extract import MAX_SCAN_PDF_BYTES, extract_statement_page
from .finance_scan_layout import LayoutRow
from .finance_scan_sample import ScanSample, render_staged_scan_sample
from .private_read_aloud import ReadAloudError
from .reader_speech_text import staged_speech_pdf
from .v2.contracts import StoragePort


_DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)


@dataclass(frozen=True)
class ScanSource:
    document_id: str
    revision_sha256: str
    physical_page: int

    def __post_init__(self):
        if (not self.document_id or len(self.document_id) > 128
                or not _DIGEST.fullmatch(self.revision_sha256)
                or type(self.physical_page) is not int or not 1 <= self.physical_page <= MAX_PAGES):
            raise ValueError("invalid authorized statement page reference")


@dataclass(frozen=True)
class ArchivedStatementLayout:
    source: ScanSource
    rows: tuple[LayoutRow, ...]


@contextmanager
def _selected_statement_pdf(storage: StoragePort, authorized_document: dict, selected: ScanSource):
    if authorized_document.get("document_id") != selected.document_id:
        raise ReadAloudError("document_unavailable", 404)
    if authorized_document.get("sha256") != selected.revision_sha256:
        raise ReadAloudError("document_changed", 409)
    with staged_speech_pdf(storage, authorized_document, MAX_SCAN_PDF_BYTES) as source:
        yield source


def read_archived_statement_layout(
    storage: StoragePort, authorized_document: dict, selected: ScanSource, *, language: str,
) -> ArchivedStatementLayout:
    """Authorize document and profile at the route before using this loader."""
    with _selected_statement_pdf(storage, authorized_document, selected) as source:
        rows = extract_statement_page(source, selected.physical_page, language=language)
        return ArchivedStatementLayout(selected, rows)


def render_archived_statement_sample(
    storage: StoragePort, authorized_document: dict, selected: ScanSource, *, language: str,
) -> ScanSample:
    """Reuse the uploaded-sample view without sending an archived PDF again."""
    with _selected_statement_pdf(storage, authorized_document, selected) as source:
        return render_staged_scan_sample(source, selected.physical_page, language=language)

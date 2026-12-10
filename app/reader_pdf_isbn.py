"""Read-only ISBN evidence from the first and last pages of a staged Reader PDF."""
from pathlib import Path
from threading import BoundedSemaphore

from .capture_analysis import isbn_candidates_from_text
from .private_read_aloud import ReadAloudError
from .reader_speech_text import MAX_READ_ALOUD_PDF_BYTES, pdf_page_count, pdf_page_text, staged_speech_pdf
from .v2.contracts import StoragePort

MAX_TEXT_CHARS = 20_000
MAX_CANDIDATES = 8
_ISBN_SLOTS = BoundedSemaphore(2)


def boundary_isbn_candidates(source: Path, *, embedded_android: bool = False) -> dict:
    """Return canonical candidates with page numbers; an incomplete search is distinct."""
    last = pdf_page_count(source, embedded_android=embedded_android)
    pages, found = [], {}
    for page in dict.fromkeys((1, last)):
        try:
            content = pdf_page_text(source, page, embedded_android=embedded_android)
        except ReadAloudError as error:
            pages.append({"page": page, "state": "unavailable", "reason": error.code})
            continue
        hits = isbn_candidates_from_text(content, limit=MAX_CANDIDATES + 1)
        limited = len(content) > MAX_TEXT_CHARS or len(hits) > MAX_CANDIDATES
        pages.append({"page": page, "state": "limited" if limited else "inspected"})
        for value in hits[:MAX_CANDIDATES]:
            found.setdefault(value, []).append(page)
    return {
        "pages": pages,
        "candidates": [{"isbn": value, "pages": at, "source": "pdf_text"} for value, at in found.items()],
    }


def inspect_reader_pdf_isbn(storage: StoragePort, document: dict, *, embedded_android: bool = False) -> dict:
    if embedded_android:
        raise ReadAloudError("pdf_extractor_unavailable", 503)
    if not _ISBN_SLOTS.acquire(blocking=False):
        raise ReadAloudError("read_aloud_busy", 503)
    try:
        with staged_speech_pdf(storage, document, MAX_READ_ALOUD_PDF_BYTES) as source:
            return boundary_isbn_candidates(source)
    finally:
        _ISBN_SLOTS.release()

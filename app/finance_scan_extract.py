"""Private, bounded local PDF word extraction for the statement preview."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
import shutil

from .finance_scan_layout import LayoutRow, parse_word_layout
from .finance_statement_scan import MAX_PAGES
from .private_read_aloud import ReadAloudError
from .reader_page_ocr import bounded_ocr_environment, recognize_pdf_page_words
from .reader_speech_text import MAX_PDF_STDOUT_BYTES, bounded_tool_output

MAX_SCAN_PDF_BYTES = 16 * 1024 * 1024


def extract_statement_page(
    source: Path, page: int, *, language: str = "de",
    usable: Callable[[tuple[LayoutRow, ...]], bool] = bool, force_ocr: bool = False,
) -> tuple[LayoutRow, ...]:
    """Read one already-authorized staged PDF, using OCR only if needed or selected."""
    if type(page) is not int or not 1 <= page <= MAX_PAGES:
        raise ValueError("invalid statement page")
    source = source.resolve(strict=True)
    if not source.is_file() or source.stat().st_size > MAX_SCAN_PDF_BYTES:
        raise ValueError("invalid or oversized staged statement PDF")
    with source.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ValueError("staged statement is not a PDF")
    # Applications must supply an owned staging file, never a request path.
    text = shutil.which("pdftotext")
    text_rows: tuple[LayoutRow, ...] = ()
    if text and not force_ocr:
        try:
            tsv = bounded_tool_output(
                [text, "-f", str(page), "-l", str(page), "-enc", "UTF-8", "-tsv", str(source), "-"],
                max_output=MAX_PDF_STDOUT_BYTES, timeout=6,
                unavailable_code="pdf_extractor_unavailable", failure_code="pdf_text_unavailable",
                timeout_code="read_aloud_timeout", env=bounded_ocr_environment(),
            )
        except ReadAloudError as exc:
            # Do not retry an overloaded or timed-out helper by rendering a
            # second time. Availability and format errors may use local OCR.
            if exc.code not in {"pdf_extractor_unavailable", "pdf_text_unavailable"}:
                raise
        else:
            text_rows = parse_word_layout(tsv, source="pdf_text").get(page, ())
            if usable(text_rows):
                return text_rows
    ocr = parse_word_layout(recognize_pdf_page_words(source, page, language), source="local_ocr")
    if set(ocr) - {1}:
        raise ValueError("unexpected page count from a single raster")
    ocr_rows = tuple(replace(row, page=page) for row in ocr.get(1, ()))
    # Keep one coherent source per page. Never merge partial text and OCR into
    # what could be mistaken for an independently confirmed booking.
    if force_ocr or usable(ocr_rows) or not text_rows:
        return ocr_rows
    return text_rows

"""Private callback used only with a version-checked Reader stage file."""
from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar
import os
from pathlib import Path
import stat

from .private_read_aloud import ReadAloudError
from .reader_speech_text import (
    MAX_PDF_FIND_BYTES, MAX_PDF_FIND_WINDOW, MAX_PDF_INSPECT_PAGES, MAX_PDF_STDOUT_BYTES,
    MAX_READ_ALOUD_PDF_BYTES,
)

_Recognizer = Callable[[int, int, int], tuple[str, str]]
_recognizer: _Recognizer | None = None
_TextExtractor = Callable[[int, int], tuple[str, str]]
_text_extractor: _TextExtractor | None = None


def register_recognizer(recognizer: _Recognizer) -> None:
    if not callable(recognizer):
        raise TypeError("Android PDF OCR recognizer must be callable")
    global _recognizer
    _recognizer = recognizer


def register_text_extractor(extractor: _TextExtractor) -> None:
    if not callable(extractor):
        raise TypeError("Android PDF text extractor must be callable")
    global _text_extractor
    _text_extractor = extractor


def configured() -> bool:
    return _recognizer is not None


def recognize(source: Path, page: int, *, clockwise: int = 0) -> str:
    recognizer = _recognizer
    if recognizer is None:
        raise ReadAloudError("ocr_unavailable", 503)
    if type(page) is not int or not 1 <= page <= 10_000:
        raise ReadAloudError("invalid_page", 404)
    if type(clockwise) is not int or clockwise not in (0, 90, 180, 270):
        raise ReadAloudError("invalid_rotation", 400)
    status, text = _invoke(source, lambda fd: recognizer(fd, page, clockwise), "ocr_unavailable")
    if status == "timeout":
        raise ReadAloudError("ocr_timeout", 503)
    if status in ("busy", "unavailable"):
        raise ReadAloudError("ocr_unavailable", 503)
    if status != "ok" or not isinstance(text, str):
        raise ReadAloudError("ocr_render_failed", 422)
    if len(text.encode("utf-8", errors="replace")) > MAX_PDF_STDOUT_BYTES:
        raise ReadAloudError("too_much_text", 413)
    text = text.strip()
    if not text:
        raise ReadAloudError("ocr_no_text", 422)
    return text


_T = TypeVar("_T")


def _invoke(source: Path, callback: Callable[[int], _T], unavailable: str) -> _T:
    try:
        with source.open("rb") as stream:
            file_info = os.fstat(stream.fileno())
            if not stat.S_ISREG(file_info.st_mode) or not 0 < file_info.st_size <= MAX_READ_ALOUD_PDF_BYTES:
                raise ReadAloudError("document_too_large", 413)
            return callback(stream.fileno())
    except ReadAloudError:
        raise
    except Exception as exc:
        # Keep Java exceptions, file paths and document text in the process.
        raise ReadAloudError(unavailable, 503) from exc


def extract_text(source: Path, page: int) -> str:
    extractor = _text_extractor
    if extractor is None:
        raise ReadAloudError("pdf_extractor_unavailable", 503)
    if type(page) is not int or not 1 <= page <= 10_000:
        raise ReadAloudError("invalid_page", 404)
    status, text = _invoke(source, lambda fd: extractor(fd, page), "pdf_text_unavailable")
    if status == "unavailable":
        raise ReadAloudError("pdf_extractor_unavailable", 503)
    if status in ("timeout", "busy"):
        raise ReadAloudError("read_aloud_timeout", 503)
    if status == "invalid_page":
        raise ReadAloudError("invalid_page", 404)
    if status == "too_much_text":
        raise ReadAloudError("too_much_text", 413)
    if status != "ok" or not isinstance(text, str):
        raise ReadAloudError("pdf_text_unavailable", 422)
    try:
        size = len(text.encode("utf-8", errors="strict"))
    except UnicodeError as exc:
        raise ReadAloudError("pdf_text_unavailable", 422) from exc
    if size > MAX_PDF_STDOUT_BYTES:
        raise ReadAloudError("too_much_text", 413)
    return text if not text or text.endswith("\n") else text + "\n"


_WindowExtractor = Callable[[int, int], tuple[str, int, int, list[str]]]
_window_extractor: _WindowExtractor | None = None
_MAX_FIND_PAGE_BYTES = 256 << 10


def register_window_extractor(extractor: _WindowExtractor) -> None:
    if not callable(extractor):
        raise TypeError("Android PDF text window extractor must be callable")
    global _window_extractor
    _window_extractor = extractor


def window_configured() -> bool:
    return _window_extractor is not None


def extract_window(source: Path, first_page: int) -> tuple[int, list[str]]:
    """Read one bounded window from the current staged PDF's text layer."""
    if type(first_page) is not int or not 1 <= first_page <= MAX_PDF_INSPECT_PAGES:
        raise ReadAloudError("invalid_page", 404)
    extractor = _window_extractor
    if extractor is None:
        raise ReadAloudError("pdf_extractor_unavailable", 503)

    result = _invoke(source, lambda fd: extractor(fd, first_page), "pdf_extractor_unavailable")
    if type(result) is not tuple or len(result) != 4 or type(result[0]) is not str:
        raise ReadAloudError("pdf_text_unavailable", 422)
    status, first, total, pages = result
    if status == "unavailable":
        raise ReadAloudError("pdf_extractor_unavailable", 503)
    if status == "busy":
        raise ReadAloudError("read_aloud_busy", 503)
    if status == "timeout":
        raise ReadAloudError("read_aloud_timeout", 503)
    if status == "invalid_page":
        raise ReadAloudError("invalid_page", 404)
    if status == "too_much_text":
        raise ReadAloudError("too_much_text", 413)
    if (status != "ok" or type(first) is not int or first != first_page
            or type(total) is not int or not first <= total <= MAX_PDF_INSPECT_PAGES
            or type(pages) is not list or len(pages) != min(MAX_PDF_FIND_WINDOW, total - first + 1)):
        raise ReadAloudError("pdf_text_unavailable", 422)
    remaining = MAX_PDF_FIND_BYTES
    for page in pages:
        if type(page) is not str:
            raise ReadAloudError("pdf_text_unavailable", 422)
        if len(page) > min(_MAX_FIND_PAGE_BYTES, remaining):
            raise ReadAloudError("too_much_text", 413)
        try:
            size = len(page.encode("utf-8", errors="strict"))
        except UnicodeError as exc:
            raise ReadAloudError("pdf_text_unavailable", 422) from exc
        if size > min(_MAX_FIND_PAGE_BYTES, remaining):
            raise ReadAloudError("too_much_text", 413)
        remaining -= size
    return total, pages.copy()

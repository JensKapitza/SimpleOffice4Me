"""Private callback used only with a version-checked Reader stage file."""
from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import stat

from .private_read_aloud import ReadAloudError
from .reader_speech_text import MAX_PDF_STDOUT_BYTES, MAX_READ_ALOUD_PDF_BYTES

_Recognizer = Callable[[int, int, int], tuple[str, str]]
_recognizer: _Recognizer | None = None


def register_recognizer(recognizer: _Recognizer) -> None:
    if not callable(recognizer):
        raise TypeError("Android PDF OCR recognizer must be callable")
    global _recognizer
    _recognizer = recognizer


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
    try:
        with source.open("rb") as stream:
            file_info = os.fstat(stream.fileno())
            if not stat.S_ISREG(file_info.st_mode) or not 0 < file_info.st_size <= MAX_READ_ALOUD_PDF_BYTES:
                raise ReadAloudError("document_too_large", 413)
            status, text = recognizer(stream.fileno(), page, clockwise)
    except ReadAloudError:
        raise
    except Exception as exc:
        # Keep Java exceptions, file paths and document text in the process.
        raise ReadAloudError("ocr_unavailable", 503) from exc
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

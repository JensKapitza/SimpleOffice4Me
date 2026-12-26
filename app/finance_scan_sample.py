"""Private, read-only rendering of one bank-statement sample page."""

import base64
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore

from .finance_scan_extract import extract_statement_page
from .finance_scan_layout import LayoutRow
from .finance_scan_suggest import propose_statement_regions, RegionSuggestion
from .private_read_aloud import ReadAloudError
from .reader_page_ocr import bounded_ocr_environment
from .reader_speech_text import bounded_tool_output

SCAN_SAMPLE_LIMIT_BYTES = 16 * 1024 * 1024
SCAN_SAMPLE_SLOT = BoundedSemaphore(1)
_SAMPLE_MAX_EDGE = 1400
SCAN_PHOTO_MAX_PIXELS = 24_000_000
_PHOTO_WORK_EDGE = 3600


def limit_scan_sample_request() -> None:
    """Apply the sample cap before CSRF reads a multipart form."""
    from flask import request

    body_limit = SCAN_SAMPLE_LIMIT_BYTES + 64 * 1024
    existing = request.max_content_length
    request.max_content_length = min(existing, body_limit) if existing is not None else body_limit
    request.max_form_parts = min(request.max_form_parts or 6, 6)
    request.max_form_memory_size = min(request.max_form_memory_size or 64 * 1024, 64 * 1024)


@dataclass(frozen=True)
class ScanSample:
    page: int
    image: str
    width: int
    height: int
    regions: tuple[RegionSuggestion, ...]
    sources: tuple[str, ...]
    recognized_rows: tuple[LayoutRow, ...] = ()


def _has_bookings(rows: tuple[LayoutRow, ...]) -> bool:
    return any(s.kind == "booking_group" for s in propose_statement_regions(rows))


def render_scan_sample(payload: bytes, page: int, *, language: str) -> ScanSample:
    if not payload.startswith(b"%PDF-") or len(payload) > SCAN_SAMPLE_LIMIT_BYTES:
        raise ValueError("invalid statement sample")
    if type(page) is not int or not 1 <= page <= 100:
        raise ValueError("invalid statement sample page")
    with TemporaryDirectory(prefix="simpleoffice-finance-sample-") as directory:
        source = Path(directory) / "sample.pdf"
        source.write_bytes(payload)
        return render_staged_scan_sample(source, page, language=language)


class ScanPhotoTooLarge(ValueError):
    """The selected photo exceeds the preview pixel limit."""


def render_scan_photo(payload: bytes, *, language: str) -> ScanSample:
    """Preview a single JPEG via an unpersisted, bounded PDF working copy."""
    from PIL import Image, ImageOps

    if not payload.startswith(b"\xff\xd8\xff") or len(payload) > SCAN_SAMPLE_LIMIT_BYTES:
        raise ValueError("invalid statement photo")
    with TemporaryDirectory(prefix="simpleoffice-finance-photo-") as directory:
        source = Path(directory) / "photo-work.pdf"
        try:
            opened = Image.open(BytesIO(payload), formats=["JPEG"])
        except Image.DecompressionBombError as oversized:
            raise ScanPhotoTooLarge("statement photo too large") from oversized
        with opened as image:
            if min(image.size) < 1:
                raise ValueError("invalid statement photo dimensions")
            if image.width * image.height > SCAN_PHOTO_MAX_PIXELS:
                raise ScanPhotoTooLarge("statement photo too large")
            # Normalize orientation and use a fresh raster without the original EXIF/GPS.
            with ImageOps.exif_transpose(image) as oriented:
                oriented.thumbnail((_PHOTO_WORK_EDGE, _PHOTO_WORK_EDGE), Image.Resampling.LANCZOS)
                with oriented.convert("RGB") as pixels, Image.new("RGB", oriented.size) as work:
                    work.paste(pixels)
                    work.save(source, "PDF", resolution=300, title="", author="")
        return render_staged_scan_sample(source, 1, language=language)


class ScanPreviewError(Exception):
    """Stable preview failure code without exposing parser errors."""

    def __init__(self, code: str, status: int):
        super().__init__(code)
        self.code = code
        self.status = status


def render_uploaded_scan_sample(stream, page_value: str, *, photo_source: bool,
                                limit: int, language: str) -> ScanSample:
    """Read, validate and render one bounded upload without persisting it."""
    payload = stream.read(limit + 1)
    if len(payload) > limit:
        raise ScanPreviewError("photo_large" if photo_source else "large", 413)
    if photo_source:
        if page_value != "1" or not payload.startswith(b"\xff\xd8\xff"):
            raise ScanPreviewError("invalid_photo", 400)
    elif not payload.startswith(b"%PDF-"):
        raise ScanPreviewError("invalid", 400)
    if not SCAN_SAMPLE_SLOT.acquire(blocking=False):
        raise ScanPreviewError("busy", 503)
    try:
        if photo_source:
            return render_scan_photo(payload, language=language)
        return render_scan_sample(payload, int(page_value), language=language)
    except ScanPhotoTooLarge:
        raise ScanPreviewError("photo_large", 413) from None
    except ReadAloudError as exc:
        raise ScanPreviewError("busy" if exc.status == 503 else "unreadable", exc.status) from None
    except (OSError, ValueError):
        raise ScanPreviewError("unreadable", 422) from None
    finally:
        SCAN_SAMPLE_SLOT.release()


def render_staged_scan_sample(source: Path, page: int, *, language: str) -> ScanSample:
    """Render a single already-authorized staged file using the same sample layout."""
    if type(page) is not int or not 1 <= page <= 100:
        raise ValueError("invalid statement sample page")
    rasterizer = shutil.which("pdftoppm")
    if not rasterizer:
        raise ReadAloudError("ocr_unavailable", 503)
    rows = extract_statement_page(source, page, language=language, usable=_has_bookings)
    if not rows:
        raise ValueError("scan sample contains no recognized words")
    png = bounded_tool_output(
        [rasterizer, "-f", str(page), "-l", str(page), "-scale-to", str(_SAMPLE_MAX_EDGE),
         "-singlefile", "-gray", "-png", str(source)],
        max_output=4 * 1024 * 1024, timeout=8, env=bounded_ocr_environment(),
        unavailable_code="ocr_unavailable", failure_code="ocr_render_failed", timeout_code="ocr_timeout",
    )
    if len(png) < 33 or png[:16] != b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR":
        raise ValueError("invalid sample raster")
    width, height = struct.unpack(">II", png[16:24])
    if not 1 <= min(width, height) <= max(width, height) <= _SAMPLE_MAX_EDGE:
        raise ValueError("invalid sample raster dimensions")
    return ScanSample(page, base64.b64encode(png).decode("ascii"), width, height,
                      propose_statement_regions(rows), tuple(sorted({r.source for r in rows})), rows)

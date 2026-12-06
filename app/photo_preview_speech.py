"""Private current-version raster preview and read-aloud for stored OCR text."""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path

from flask import abort, current_app, g, make_response, send_file
from PIL import Image, UnidentifiedImageError

from .access_control import has_feature
from .auth import login_required
from .document_transfer_access import transferable
from .documents_core import IMAGE_SUFFIXES, _bound_preview_text, _recognized_preview_text, _store, bp
from .private_read_aloud import ReadAloudError, private_audio_response, read_aloud_error, read_aloud_request
from .reader_speech_text import plain_text_sections, verified_speech_source
from .v2.contracts import LogicalObjectId
from .v2.storage_runtime import storage_for

INLINE_RASTER_FORMATS = {".jpg": ("JPEG", "image/jpeg"), ".jpeg": ("JPEG", "image/jpeg"),
                         ".png": ("PNG", "image/png")}
MAX_INLINE_BYTES = 8 * 1024 * 1024
MAX_INLINE_PIXELS = 16_000_000
MAX_SPEECH_SOURCE_BYTES = 16 * 1024 * 1024


def inline_photo_eligible(document, stored):
    """Use only current, bounded image metadata to decide whether to render inline."""
    suffix = Path(str(document.get("last_path", ""))).suffix.casefold()
    expected = INLINE_RASTER_FORMATS.get(suffix)
    analysis = document.get("image_analysis")
    if not expected or stored is None or not isinstance(analysis, dict) or not transferable(document):
        return False
    digest = str(document.get("sha256") or "")
    width, height = analysis.get("width"), analysis.get("height")
    return (
        bool(re.fullmatch(r"[a-f0-9]{64}", digest))
        and stored.version == digest
        and analysis.get("source_sha256") == digest
        and str(analysis.get("format", "")).upper() == expected[0]
        and isinstance(stored.size, int) and not isinstance(stored.size, bool)
        and 0 < stored.size <= MAX_INLINE_BYTES
        and isinstance(width, int) and not isinstance(width, bool) and width > 0
        and isinstance(height, int) and not isinstance(height, bool) and height > 0
        and width * height <= MAX_INLINE_PIXELS
    )


def _inline_photo_is_renderable(document, stored, storage):
    """Verify the bounded current image bytes before putting them in an <img>."""
    if not inline_photo_eligible(document, stored):
        return False
    suffix = Path(str(document.get("last_path", ""))).suffix.casefold()
    image_format = INLINE_RASTER_FORMATS[suffix][0]
    try:
        payload = verified_speech_source(storage, document, MAX_INLINE_BYTES)
        with Image.open(io.BytesIO(payload), formats=[image_format]) as image:
            analysis = document["image_analysis"]
            if (image.format != image_format
                    or image.size != (analysis["width"], analysis["height"])
                    or image.width * image.height > MAX_INLINE_PIXELS):
                return False
            image.verify()
    except (ReadAloudError, UnidentifiedImageError, OSError, SyntaxError,
            ValueError, Image.DecompressionBombError):
        return False
    return True


def _photo(document_id):
    if not has_feature(g.user, "documents"):
        raise ReadAloudError("document_unavailable", 403)
    try:
        # Metadata and OCR are not sufficient to authorize reading the original.
        row = _store().get_document(document_id)
    except (ValueError, OSError):
        raise ReadAloudError("document_unavailable", 404) from None
    if row["document_id"] != document_id or not transferable(row):
        raise ReadAloudError("document_unavailable", 404)
    suffix = Path(str(row.get("last_path", ""))).suffix.casefold()
    if suffix not in IMAGE_SUFFIXES:
        raise ReadAloudError("document_unavailable", 404)
    storage = storage_for(current_app.config["DOCUMENT_ROOT"], str(g.user["username"]))
    if not storage.stat(LogicalObjectId(document_id)).ok:
        raise ReadAloudError("document_unavailable", 404)
    return row, suffix, storage


def ocr_excerpt(document, text):
    """The same bounded excerpt shown on the page, bound to file and OCR revision."""
    digest = str(document.get("sha256") or "")
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or not text.strip() or not transferable(document):
        return "", 0
    payload = text.encode("utf-8", errors="replace")
    try:
        sections = plain_text_sections(payload)
    except ReadAloudError:
        return "", 0
    version = hashlib.sha256(digest.encode("ascii") + b"\0" + payload).hexdigest()
    return version, len(sections)


def detail_context(document, text, actor):
    """Prepare version-bound OCR controls and the bounded inline-photo flag."""
    version, sections = ocr_excerpt(document, text)
    storage = storage_for(current_app.config["DOCUMENT_ROOT"], str(actor))
    stored = storage.stat(LogicalObjectId(document["document_id"]))
    return {
        "photo_speech_version": version,
        "photo_speech_sections": sections,
        "show_photo_inline": _inline_photo_is_renderable(
            document, stored.value if stored.ok else None, storage
        ),
    }


@bp.post("/<document_id>/read-aloud/photo-ocr")
@login_required
def photo_ocr_read_aloud(document_id):
    if not has_feature(g.user, "documents"):
        return read_aloud_error("document_unavailable", 403)
    try:
        section, expected = read_aloud_request()

        def load():
            document, suffix, storage = _photo(document_id)
            text, _ = _bound_preview_text(_recognized_preview_text(document, suffix))
            version, count = ocr_excerpt(document, text)
            if not count:
                raise ReadAloudError("no_text", 422)
            if version != expected:
                raise ReadAloudError("document_changed", 409)
            if section > count:
                raise ReadAloudError("invalid_page", 404)
            verified_speech_source(storage, document, MAX_SPEECH_SOURCE_BYTES)
            return plain_text_sections(text.encode("utf-8", errors="replace"))[section - 1]

        return private_audio_response(load, language=g.language, recheck_source=True, allow_device_voice=True)
    except ReadAloudError as exc:
        return read_aloud_error(exc.code, exc.status)


@bp.get("/<document_id>/photo-preview")
@login_required
def bounded_photo_preview(document_id):
    """Show a small verified JPEG/PNG if no generated thumbnail is ready."""
    try:
        document, suffix, storage = _photo(document_id)
        if suffix not in INLINE_RASTER_FORMATS:
            abort(404)
        image_format, mime = INLINE_RASTER_FORMATS[suffix]
        payload = verified_speech_source(storage, document, MAX_INLINE_BYTES)
        with Image.open(io.BytesIO(payload), formats=[image_format]) as image:
            if image.format != image_format or not 1 <= image.width * image.height <= MAX_INLINE_PIXELS:
                abort(415)
            image.verify()
    except ReadAloudError as exc:
        abort(exc.status)
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        abort(415)
    response = make_response(send_file(io.BytesIO(payload), mimetype=mime, conditional=False, etag=False))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response

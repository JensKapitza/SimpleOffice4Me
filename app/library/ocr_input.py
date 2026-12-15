"""Validate and prepare OCR inputs, then select an existing local recognizer."""
from __future__ import annotations

import io
from PIL import Image, UnidentifiedImageError
from .image_preprocessing import MAX_UPLOAD, optimize_page

PDF_MAGIC = b"%PDF-"


def optimize_upload(data: bytes, *, brighten: bool = True, straighten: bool = True,
                    page: int = 0) -> tuple[bytes, str]:
    """Return an optimized PNG and the detected input format."""
    if not data or len(data) > MAX_UPLOAD:
        raise ValueError("Datei fehlt oder überschreitet 12 MiB")
    if data.startswith(PDF_MAGIC):
        import shutil
        import subprocess
        import tempfile
        from pathlib import Path
        executable = shutil.which("pdftoppm")
        if not executable:
            raise ValueError("PDF-Bildumwandlung ist auf diesem Server nicht verfügbar")
        if not 0 <= page < 2000:
            raise ValueError("PDF-Seite ungültig")
        try:
            with tempfile.TemporaryDirectory(prefix="library-pdf-") as directory:
                source = Path(directory) / "input.pdf"
                prefix = Path(directory) / "page"
                source.write_bytes(data)
                source.chmod(0o600)
                result = subprocess.run([executable, "-f", str(page + 1), "-l", str(page + 1),
                                         "-singlefile", "-scale-to", "2000", "-png", "--",
                                         str(source), str(prefix)], stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        timeout=15, check=False)
                target = prefix.with_suffix(".png")
                if result.returncode or not target.is_file() or target.stat().st_size > MAX_UPLOAD:
                    raise ValueError("PDF konnte nicht gerendert werden")
                raster = target.read_bytes()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("PDF konnte nicht gerendert werden") from exc
        return optimize_page(raster, brighten=brighten, straighten=straighten), "pdf"
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP", "TIFF", "BMP"}:
                raise ValueError("Bildformat wird nicht unterstützt")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Dateiformat wird nicht unterstützt") from exc
    return optimize_page(data, brighten=brighten, straighten=straighten), "image"


def recognize_library_page(data: bytes, prepared: bytes, *, source_format: str,
                           mode: str) -> dict:
    """Reuse the original-photo path; prepared mode and PDFs keep their page OCR."""
    if source_format == "image" and mode == "original":
        from ..inventory_capture_vision import capture_ocr

        return capture_ocr(data, optimized=prepared, timeout=15)

    import tempfile
    from pathlib import Path
    from .. import android_image_ocr
    from ..object_vision import _run_tesseract, analyze_ocr

    with tempfile.TemporaryDirectory(prefix="library-ocr-") as directory:
        path = Path(directory) / "page.png"
        path.write_bytes(prepared)
        if android_image_ocr.native_only():
            return analyze_ocr(path)
        return {**_run_tesseract(path, timeout=15), "engine": "tesseract"}


def original_photo_ocr_available() -> bool:
    from .. import android_image_ocr
    if android_image_ocr.native_only():
        return android_image_ocr.configured()
    from ..optional_ocr_runtime import host_available, managed_python

    return managed_python() is not None or host_available()


def library_book_suggestions(result: dict, *, source_format: str) -> dict:
    """Bounded, local candidates only: an OCR result is not book metadata."""
    from ..capture_analysis import isbn_candidates_from_text, labelled_book_candidates, split_cover_hierarchy

    text = str(result.get("text") or "")[:20_000]
    other = result.get("source_texts")
    samples = [text]
    if isinstance(other, list):
        samples.extend(value[:20_000] for value in other[:4] if isinstance(value, str))
    samples = list(dict.fromkeys(samples))
    labels = labelled_book_candidates(samples)
    isbn = list(dict.fromkeys(
        code for sample in samples for code in isbn_candidates_from_text(sample, limit=8)
    ))[:8]
    blocks = result.get("blocks")
    cover = split_cover_hierarchy(blocks[:50]) if source_format == "image" and isinstance(blocks, list) else {}
    if cover.get("title_confident"):
        for field in ("title", "subtitle", "authors"):
            value = cover.get(field)
            candidates = ([value] if isinstance(value, str) else value) or []
            merged = list(dict.fromkeys([*labels.get(field, []), *candidates]))[:8]
            if merged:
                labels[field] = merged
    return {"isbn": isbn, **labels}

"""Pure helpers for the photo capture inbox (books vs objects).

All guesses are labeled with their source (OCR text, ISBN pattern,
local ML label, cached metadata). Nothing here invents authors or
titles: missing data is reported as missing fields for the user to
correct before adopting a draft.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from .inventory import normalize_isbn

_ISBN13_RE = re.compile(r"(?<!\d)(97[89]\d{10})(?!\d)")
_ISBN13_LOOSE_RE = re.compile(r"(?<!\d)(97[89](?:[\- ]?\d){10})(?!\d)")
_ISBN10_RE = re.compile(r"(?<!\d)(\d{9}[0-9Xx])(?!\d)")
_ISBN10_LOOSE_RE = re.compile(r"(?<!\d)(\d(?:[\- ]?\d){8}[\- ]?[0-9Xx])(?!\d)")
_SEP_RE = re.compile(r"[\- ]")
_ISBN_SCAN_LIMIT = 20_000
# A loose ISBN-13 occupies at most 23 characters, plus one boundary character.
_ISBN_RIGHT_CONTEXT = 24
_YEAR_RE = re.compile(r"(?<!\d)((?:1[5-9]|20)\d{2})(?!\d)")
_MAX_LINE = 120
_MAX_MERGED_TAGS = 12
_MAX_TITLE_LINES = 3


def _visible_isbns(text: str, *, max_end: int | None = None) -> Iterator[str]:
    """Prefer whole ISBN-13s and never interpret their suffixes as ISBN-10s."""
    if max_end is None:
        max_end = len(text)
    accepted_spans: list[tuple[int, int]] = []

    def already_accepted(start: int, end: int) -> bool:
        return any(start < prior_end and end > prior_start for prior_start, prior_end in accepted_spans)

    for pattern in (_ISBN13_RE, _ISBN13_LOOSE_RE):
        for match in pattern.finditer(text):
            if match.end() > max_end:
                break
            if already_accepted(*match.span()):
                continue
            # The normalizer strips non-ASCII digits, potentially changing
            # a 13-digit match into a different, valid ISBN-10.
            if not match.group(1).isascii():
                continue
            try:
                code = normalize_isbn(_SEP_RE.sub("", match.group(1)))
            except ValueError:
                continue
            accepted_spans.append(match.span())
            yield code

    # A complete 978/979 token owns its span even if its checksum fails.
    # Otherwise a separated suffix may look like an unrelated valid ISBN-10.
    for pattern in (_ISBN10_RE, _ISBN10_LOOSE_RE):
        # Both iterators move forward through the source. Keep just the next
        # possible overlap, not a list of every rejected ISBN-13 in OCR text.
        full_matches = _ISBN13_LOOSE_RE.finditer(text)
        full = next(full_matches, None)
        for match in pattern.finditer(text):
            start, end = match.span()
            if end > max_end:
                break
            while full is not None and full.end() <= start:
                full = next(full_matches, None)
            if (full is not None and full.start() < end) or already_accepted(start, end):
                continue
            try:
                code = normalize_isbn(_SEP_RE.sub("", match.group(1)))
            except ValueError:
                continue
            accepted_spans.append(match.span())
            yield code


def isbn_from_text(text: str) -> str:
    """Return the first checksum-valid ISBN found in free text, else empty."""
    return next(_visible_isbns(str(text or "")), "")


def isbn_candidates_from_text(text: str, limit: int = 8) -> list[str]:
    """Collect valid visible ISBNs without mistaking a suffix for another ISBN."""
    candidates: list[str] = []
    # Keep bounded right context for lookahead and ISBN-13 overlap detection,
    # but never return a token extending beyond the original scan budget.
    for code in _visible_isbns(text[:_ISBN_SCAN_LIMIT + _ISBN_RIGHT_CONTEXT], max_end=_ISBN_SCAN_LIMIT):
        if code not in candidates:
            candidates.append(code)
        if len(candidates) >= limit:
            break
    return candidates


def labelled_book_candidates(samples: list[str]) -> dict[str, list[str]]:
    """Only explicit labels here; uncertain cover hierarchy stays a separate source."""
    labels = {
        "titel": "title", "title": "title", "autor": "authors", "autoren": "authors",
        "author": "authors", "authors": "authors", "verlag": "publisher", "publisher": "publisher",
        "erscheinungsjahr": "year", "jahr": "year", "year": "year",
        "untertitel": "subtitle", "subtitle": "subtitle",
    }
    found: dict[str, list[str]] = {}
    seen: dict[str, set[str]] = {}
    for sample in samples:
        for line in str(sample or "")[:20_000].splitlines():
            label, separator, raw = line.partition(":")
            field = labels.get(label.strip().casefold())
            if not field or not separator:
                continue
            value = " ".join(raw.split())[:300]
            if field == "year":
                value = value if re.fullmatch(r"[0-9]{4}", value) and extract_year(value) else ""
            if value and value.casefold() not in seen.setdefault(field, set()):
                if len(found.setdefault(field, [])) < 8:
                    found[field].append(value)
                    seen[field].add(value.casefold())
    return found


def extract_year(text: str) -> str:
    """Return the first plausible publication year in free text, else ""."""
    current = datetime.now().year
    for match in _YEAR_RE.finditer(str(text or "")):
        year = int(match.group(1))
        if 1500 <= year <= current + 1:
            return str(year)
    return ""


def title_lines(text: str, limit: int = _MAX_TITLE_LINES) -> list[str]:
    """Return candidate title lines (OCR order) for the user to pick from."""
    lines: list[str] = []
    for raw in str(text or "").splitlines():
        line = " ".join(raw.split())[:_MAX_LINE].strip()
        if not line or isbn_from_text(line):
            continue
        if line not in lines:
            lines.append(line)
        if len(lines) >= limit:
            break
    return lines


_NAME_WORD_RE = re.compile(r"[A-ZÄÖÜ][a-zäöüß]+(?:[.'\-][A-ZÄÖÜa-zäöüß]+)*$")
_NON_TITLE_LINE_RE = re.compile(r"^[\d\s\-–—.,:;!?/()×x|]+$")
_MIN_HIERARCHY_CONFIDENCE = 0.6
_MIN_TITLE_CONFIDENCE = 0.8
_TITLE_RUN_RATIO = 0.6
_TITLE_DOMINANCE_RATIO = 1.5
_MAX_AUTHOR_LINES = 2
_MAX_SUBTITLE_LINES = 2


def _hierarchy_line(block: Any) -> dict[str, Any] | None:
    """Normalize one OCR block into a candidate cover line or drop it."""
    if not isinstance(block, dict):
        return None
    text = " ".join(str(block.get("text", "") or "").split())[:_MAX_LINE]
    if len(text) < 2 or isbn_from_text(text):
        return None
    if _NON_TITLE_LINE_RE.match(text):
        return None
    try:
        confidence = float(block.get("confidence", 0.0) or 0.0)
    except (TypeError, ValueError):
        return None
    if confidence < _MIN_HIERARCHY_CONFIDENCE:
        return None
    points = block.get("box") or []
    xs = [float(p[0]) for p in points if len(p) > 0]
    ys = [float(p[1]) for p in points if len(p) > 1]
    if len(xs) < 3 or len(ys) < 3:
        return None
    return {
        "text": text,
        "confidence": confidence,
        "center_y": sum(ys) / len(ys),
        "center_x": sum(xs) / len(xs),
        "height": max(ys) - min(ys),
    }


def _looks_like_name(text: str) -> bool:
    """Conservative person-name shape (2+ capitalized words, no digits)."""
    words = text.split()
    if len(words) < 2 or len(text) > 80:
        return False
    if any(char.isdigit() for char in text):
        return False
    return all(bool(_NAME_WORD_RE.match(word)) for word in words)


def split_cover_hierarchy(blocks: Any) -> dict[str, Any]:
    """Split OCR blocks into author, title and subtitle (pure, fail-closed).

    Cover typography — not text order — decides: the tallest line and its
    similarly tall neighbours form the title, a smaller name-shaped line
    directly above forms the author, smaller lines directly below form the
    subtitle. Without usable block geometry (or without a clearly dominant
    title) every field stays empty and ``title_confident`` is False, so the
    caller never mistakes an author line for a book title. Real cover text
    is never hardcoded here; only relative sizes, positions and confidence
    thresholds steer the split.
    """
    empty = {
        "title": "", "subtitle": "", "authors": [],
        "title_confident": False, "title_evidence": "",
    }
    if not isinstance(blocks, list):
        return dict(empty)
    lines = []
    for block in blocks:
        line = _hierarchy_line(block)
        if line and line["height"] > 0:
            lines.append(line)
    if len(lines) < 2:
        return dict(empty)
    lines.sort(key=lambda item: (item["center_y"], item["center_x"]))
    tallest = max(lines, key=lambda item: item["height"])
    smallest_title_height = tallest["height"] * _TITLE_RUN_RATIO
    title_idx = lines.index(tallest)
    top = title_idx
    while top - 1 >= 0 and lines[top - 1]["height"] >= smallest_title_height:
        top -= 1
    bottom = title_idx
    while (
        bottom + 1 < len(lines)
        and lines[bottom + 1]["height"] >= smallest_title_height
    ):
        bottom += 1
    title_run = lines[top:bottom + 1]
    if any(item["confidence"] < _MIN_TITLE_CONFIDENCE for item in title_run):
        return dict(empty)
    rest = [item for item in lines if item not in title_run]
    if not rest:
        return dict(empty)
    median_rest = sorted(item["height"] for item in rest)[len(rest) // 2]
    if min(item["height"] for item in title_run) < (
        median_rest * _TITLE_DOMINANCE_RATIO
    ):
        return dict(empty)
    authors: list[str] = []
    for item in lines[:top]:
        if item["height"] >= smallest_title_height:
            return dict(empty)
        if _looks_like_name(item["text"]):
            authors.append(item["text"])
        if len(authors) >= _MAX_AUTHOR_LINES:
            break
    subtitle_parts: list[str] = []
    for item in lines[bottom + 1:]:
        if len(subtitle_parts) >= _MAX_SUBTITLE_LINES:
            break
        if item["height"] >= min(
            run_item["height"] for run_item in title_run
        ):
            break
        subtitle_parts.append(item["text"])
    title = " ".join(item["text"] for item in title_run)
    evidence = (
        f"{len(title_run)} Zeile(n), Höhe "
        f"{min(item['height'] for item in title_run):.0f}-"
        f"{max(item['height'] for item in title_run):.0f}px, "
        f"Konfidenz {min(item['confidence'] for item in title_run):.2f}"
    )
    return {
        "title": title,
        "subtitle": " ".join(subtitle_parts),
        "authors": authors,
        "title_confident": True,
        "title_evidence": evidence,
    }


def route_kind(
    isbn: str, ml_label: str, ml_available: bool, ml_item_type: str = ""
) -> dict[str, Any]:
    """Route a capture to the book or object flow with an honest reason."""
    if isbn:
        return {
            "kind": "book",
            "reason": "ISBN im Foto erkannt",
            "needs_name": False,
        }
    if ml_available and str(ml_item_type or "").strip().lower() == "book":
        return {
            "kind": "book",
            "reason": "Buch erkannt (ML-Typ), ISBN fehlt",
            "needs_name": False,
        }
    label = " ".join(str(ml_label or "").split())[:_MAX_LINE]
    if ml_available and label:
        return {
            "kind": "object",
            "reason": f"Objekt erkannt: {label}",
            "needs_name": False,
        }
    return {
        "kind": "object",
        "reason": "manuell einordnen",
        "needs_name": True,
    }


def missing_book_fields(prefill: dict[str, Any]) -> list[str]:
    """List empty book fields the user must complete before adopting."""
    missing = []
    if not str(prefill.get("title", "") or "").strip():
        missing.append("title")
    if not prefill.get("authors"):
        missing.append("authors")
    if not str(prefill.get("year", "") or "").strip():
        missing.append("year")
    if not str(prefill.get("isbn", "") or "").strip():
        missing.append("isbn")
    return missing


def combine_batch_analyses(analyses: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge per-photo payloads of one book group (pure, no guessing).

    The first valid ISBN wins; differing ISBNs across photos set
    ``isbn_conflict`` and clear the merged ISBN so the user must pick
    the correct one. Titles, authors, year and publisher take the
    first non-empty value in capture order; title lines are deduped
    across photos. The description prefill takes the first non-empty
    photo note, tags are unioned deduplicated (capped); every photo
    keeps its own note/tags breakdown so the merge stays reviewable.
    Duplicates are merged by object id, ML models are
    listed honestly per photo — nothing is silently dropped.
    """
    rows = [row for row in (analyses or []) if isinstance(row, dict)]
    photos: list[dict[str, Any]] = []
    isbns: list[str] = []
    titles: list[str] = []
    authors: list[str] = []
    years: list[str] = []
    publishers: list[str] = []
    notes: list[str] = []
    merged_tags: list[str] = []
    seen_tags: set[str] = set()
    merged_lines: list[str] = []
    duplicates: dict[str, dict[str, Any]] = {}
    models: list[str] = []
    book_votes = 0
    analyzed = 0
    for row in rows:
        if not row.get("ok"):
            continue
        analyzed += 1
        photo_id = str(row.get("photo_id", "") or "")
        isbn = str(row.get("isbn", "") or "").strip()
        if isbn and isbn not in isbns:
            isbns.append(isbn)
        prefill = row.get("prefill", {})
        if not isinstance(prefill, dict):
            prefill = {}
        title = str(prefill.get("title", "") or "").strip()
        if title:
            titles.append(title)
        for name in prefill.get("authors", []) or []:
            clean = str(name or "").strip()
            if clean and clean not in authors:
                authors.append(clean)
        year = str(prefill.get("year", "") or "").strip()
        if year:
            years.append(year)
        publisher = str(prefill.get("publisher", "") or "").strip()
        if publisher:
            publishers.append(publisher)
        note = str(prefill.get("description", "") or "").strip()
        if note and note not in notes:
            notes.append(note)
        photo_tags = prefill.get("tags", [])
        if isinstance(photo_tags, list):
            for tag in photo_tags:
                if not isinstance(tag, str):
                    continue
                clean_tag = " ".join(tag.split())
                if not clean_tag:
                    continue
                key = clean_tag.casefold()
                if key in seen_tags:
                    continue
                seen_tags.add(key)
                if len(merged_tags) < _MAX_MERGED_TAGS:
                    merged_tags.append(clean_tag)
        for line in prefill.get("title_lines", []) or []:
            clean = " ".join(str(line or "").split())[:_MAX_LINE].strip()
            if clean and clean not in merged_lines and not isbn_from_text(clean):
                merged_lines.append(clean)
        for dup in row.get("duplicates", []) or []:
            if isinstance(dup, dict) and dup.get("object_id"):
                duplicates.setdefault(str(dup["object_id"]), dict(dup))
        ml = row.get("ml", {})
        if not isinstance(ml, dict):
            ml = {}
        model = " ".join(str(ml.get("model", "") or "").split())[:_MAX_LINE]
        if ml.get("available") and model and model not in models:
            models.append(model)
        if str(row.get("kind", "") or "") == "book":
            book_votes += 1
        ocr = row.get("ocr", {})
        if not isinstance(ocr, dict):
            ocr = {}
        photo_note = str(prefill.get("description", "") or "").strip()
        photo_tag_list = prefill.get("tags", [])
        photo_tag_list = [
            tag for tag in photo_tag_list if isinstance(tag, str)
        ] if isinstance(photo_tag_list, list) else []
        photos.append({
            "photo_id": photo_id,
            "isbn": isbn,
            "kind": str(row.get("kind", "") or ""),
            "kind_reason": str(row.get("kind_reason", "") or ""),
            "ml_available": bool(ml.get("available")),
            "ml_label": str(ml.get("label", "") or ""),
            "ml_note": photo_note,
            "ml_tags": photo_tag_list,
            "ml_model": model,
            "ml_provider_label": str(ml.get("provider_label", "") or ""),
            "ml_error": str(ml.get("error", "") or ""),
            "ocr_engine": str(ocr.get("engine", "") or ""),
            "ocr_status": str(ocr.get("status", "") or ""),
        })
    isbn_conflict = len(isbns) > 1
    isbn = "" if isbn_conflict else (isbns[0] if isbns else "")
    warnings: list[str] = []
    if isbn_conflict:
        warnings.append(
            "Fotos zeigen unterschiedliche ISBNs — "
            "bitte korrekte ISBN wählen."
        )
    if analyzed and analyzed < len(rows):
        warnings.append(
            "Nicht alle Fotos konnten analysiert werden — "
            "Einzelwerte bleiben erhalten."
        )
    if isbn:
        kind: dict[str, Any] = {
            "kind": "book",
            "reason": "ISBN in der Buchgruppe erkannt",
            "needs_name": False,
        }
    elif book_votes:
        kind = {
            "kind": "book",
            "reason": f"Buch in {book_votes} von {analyzed} Fotos",
            "needs_name": False,
        }
    else:
        kind = {"kind": "object", "reason": "manuell einordnen",
                "needs_name": True}
    prefill_merged: dict[str, Any] = {
        "isbn": isbn,
        "description": notes[0] if notes else "",
        "tags": merged_tags,
    }
    if kind["kind"] == "book":
        prefill_merged.update({
            "title": titles[0] if titles else "",
            "authors": authors,
            "year": years[0] if years else "",
            "publisher": publishers[0] if publishers else "",
            "title_lines": merged_lines[:9],
        })
        missing = missing_book_fields(prefill_merged)
    else:
        first_label = next(
            (photo["ml_label"] for photo in photos if photo["ml_label"]), "")
        prefill_merged.update({"name": first_label})
        missing = [] if first_label else ["name"]
    if isbn_conflict and "isbn" not in missing:
        missing.append("isbn")
    return {
        "photo_count": len(rows),
        "analyzed_count": analyzed,
        "isbn": isbn,
        "isbn_conflict": isbn_conflict,
        "isbn_candidates": isbns,
        "kind": kind["kind"],
        "kind_reason": kind["reason"],
        "needs_name": kind["needs_name"],
        "prefill": prefill_merged,
        "duplicates": list(duplicates.values()),
        "missing_fields": missing,
        "ml_models": models,
        "photos": photos,
        "warnings": warnings,
    }

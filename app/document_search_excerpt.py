"""Short, display-only excerpts of current authorized document text."""
from __future__ import annotations

import re

_TEXT_SCAN_LIMIT = 256 * 1024
_EXCERPT_CONTEXT = 75
_FALLBACK_LENGTH = 180


def excerpt_pattern(terms: tuple[tuple[str, bool, bool], ...]) -> re.Pattern | None:
    alternatives = []
    for phrase, prefix, contains in sorted(terms, key=lambda term: -len(term[0])):
        term = re.escape(" ".join(phrase.split()))
        if not contains:
            term = r"(?<!\w)" + term
            if not prefix:
                term += r"(?!\w)"
        alternatives.append(term)
    return re.compile("|".join(alternatives), re.IGNORECASE) if alternatives else None


def current_text_excerpt(
    metadata: dict, pattern: re.Pattern | None, *, image: bool = False, image_ocr_current: bool = False,
) -> dict[str, str] | None:
    digest = metadata.get("sha256")
    extraction = metadata.get("text_extraction")
    if image:
        if not image_ocr_current:
            return None
        raw = metadata.get("ocr_text")
    elif (isinstance(digest, str) and digest and isinstance(extraction, dict)
          and extraction.get("source_sha256") == digest
          and extraction.get("status") in ("completed", "partial")):
        raw = metadata.get("extracted_text")
    else:
        return None
    if not isinstance(raw, str):
        return None
    text = " ".join(raw[:_TEXT_SCAN_LIMIT].split())
    if not text:
        return None
    match = pattern.search(text) if pattern is not None else None
    if match is None:
        end = min(_FALLBACK_LENGTH, len(text))
        return {"before": text[:end] + ("…" if end < len(text) or len(raw) > _TEXT_SCAN_LIMIT else ""),
                "match": "", "after": ""}
    left = max(0, match.start() - _EXCERPT_CONTEXT)
    right = min(len(text), match.end() + _EXCERPT_CONTEXT)
    return {"before": ("…" if left else "") + text[left:match.start()],
            "match": match.group(),
            "after": text[match.end():right] + ("…" if right < len(text) or len(raw) > _TEXT_SCAN_LIMIT else "")}

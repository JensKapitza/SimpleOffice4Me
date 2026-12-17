"""Preserve local PDF/OCR word positions for bank-statement review."""

from collections.abc import Sequence
from dataclasses import dataclass
import math

from .finance_statement_scan import MAX_PAGES

_MAX_OUTPUT = 4 * 1024 * 1024
_MAX_WORDS = 30_000
_MAX_EDGES = 20_000
_PDF_FIELDS = "level page_num par_num block_num line_num word_num left top width height conf text"
_OCR_FIELDS = _PDF_FIELDS.replace("par_num block_num", "block_num par_num")


@dataclass(frozen=True)
class LayoutWord:
    text: str
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class LayoutRow:
    page: int
    source: str
    words: tuple[LayoutWord, ...]

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)


def _bounds(fields: list[str]) -> tuple[float, float, float, float]:
    try:
        box = tuple(float(v) for v in fields[6:10])
    except ValueError:
        raise ValueError("invalid layout bounds") from None
    if not all(math.isfinite(v) and 0 <= v <= _MAX_EDGES for v in box):
        raise ValueError("invalid layout bounds")
    return box[0], box[1], box[2], box[3]


def parse_word_layout(tsv: bytes, *, source: str) -> dict[int, tuple[LayoutRow, ...]]:
    """Read bounded local Poppler or Tesseract TSV; coordinates are normalized to each page."""
    if source not in {"pdf_text", "local_ocr"} or len(tsv) > _MAX_OUTPUT:
        raise ValueError("invalid or oversized layout")
    lines = tsv.decode("utf-8").splitlines()
    expected = _PDF_FIELDS if source == "pdf_text" else _OCR_FIELDS
    if not lines or lines[0].split("\t") != expected.split():
        raise ValueError("invalid layout header")
    pages: dict[int, tuple[float, float, list[LayoutWord]]] = {}
    count = 0
    for line in lines[1:]:
        fields = line.split("\t", 11)
        if len(fields) != 12 or fields[0] not in {"1", "2", "3", "4", "5"}:
            raise ValueError("invalid layout row")
        if fields[0] not in {"1", "5"}:
            continue
        if not fields[1].isascii() or not fields[1].isdecimal() or len(fields[1]) > 3:
            raise ValueError("invalid layout page")
        page = int(fields[1])
        if not 1 <= page <= MAX_PAGES:
            raise ValueError("invalid layout page")
        x, y, width, height = _bounds(fields)
        if fields[0] == "1":
            # Poppler can repeat a word position in its Level 1 row after
            # page one. Word boxes are already page-local; use only the size.
            if page in pages or not width or not height or (source == "local_ocr" and (x or y)):
                raise ValueError("invalid layout page bounds")
            pages[page] = (width, height, [])
            continue
        if page not in pages:
            raise ValueError("layout word without page")
        pw, ph, words = pages[page]
        text = fields[11].strip()
        if not text:
            continue
        count += 1
        # The text layer can round a word at the raster/page edge slightly out.
        if (count > _MAX_WORDS or len(text) > 1024 or not width or not height
                or x + width > pw + 1 or y + height > ph + 1):
            raise ValueError("invalid or oversized layout word")
        words.append(LayoutWord(text, x / pw, y / ph, width / pw, height / ph))
    return {page: _group_rows(page, source, words) for page, (_, _, words) in pages.items()}


def _group_rows(page: int, source: str, words: Sequence[LayoutWord]) -> tuple[LayoutRow, ...]:
    def center(word: LayoutWord) -> float:
        return word.y + word.height / 2

    groups: list[list[LayoutWord]] = []
    for word in sorted(words, key=lambda w: (center(w), w.x)):
        # Compare with the first word on the row, not the last: no chain
        # of overlapping boxes can drift into the next booking.
        if groups:
            anchor = groups[-1][0]
            max_delta = min(0.006, min(word.height, anchor.height) * 0.4)
            if center(word) - center(anchor) <= max_delta:
                groups[-1].append(word)
                continue
        groups.append([word])
    return tuple(
        LayoutRow(page, source, tuple(sorted(group, key=lambda w: w.x))) for group in groups
    )


def crop_rows(
    rows: Sequence[LayoutRow], *, left: float, top: float, right: float, bottom: float,
) -> tuple[LayoutRow, ...]:
    """Apply a saved normalized page region, retaining word positions and page identity."""
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
        raise ValueError("invalid statement region")
    cropped = []
    for row in rows:
        words = tuple(
            w for w in row.words
            if left <= w.x + w.width / 2 < right and top <= w.y + w.height / 2 < bottom
        )
        if words:
            cropped.append(LayoutRow(row.page, row.source, words))
    return tuple(cropped)

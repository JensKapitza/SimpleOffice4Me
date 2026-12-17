"""Conservative geometry for one uniquely identified native PDF phrase."""
import math
import re
from pathlib import Path
import shutil
from struct import unpack_from
import unicodedata

from defusedxml import ElementTree as ET
from defusedxml.common import DefusedXmlException

from .private_read_aloud import ReadAloudError
from .reader_speech_text import MAX_PDF_INSPECT_PAGES, bounded_tool_output

MAX_GEOMETRY_BYTES = 512 * 1024
_PREFIX = "{http://www.w3.org/1999/xhtml}"


def _tokens(text):
    return unicodedata.normalize("NFC", text).casefold().split()


def _unique_rectangles(body: bytes, words: list[str]):
    root = ET.fromstring(body)
    pages = root.findall(f".//{_PREFIX}page")
    if len(pages) != 1:
        return None
    page = pages[0]
    width, height = (float(page.attrib[key]) for key in ("width", "height"))
    if not all(math.isfinite(x) and 0 < x <= 20_000 for x in (width, height)):
        return None
    match = None
    for line in page.findall(f".//{_PREFIX}line"):
        nodes = line.findall(f"{_PREFIX}word")
        values = [_tokens(node.text or "") for node in nodes]
        for index in range(len(values) - len(words) + 1):
            if values[index:index + len(words)] != [[word] for word in words]:
                continue
            if match is not None:
                return None
            match = nodes[index:index + len(words)]
    if not match:
        return None
    boxes = []
    for node in match:
        x0, y0, x1, y1 = (float(node.attrib[key]) for key in ("xMin", "yMin", "xMax", "yMax"))
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            return None
        boxes.append((x0 / width, y0 / height, x1 / width, y1 / height))
    return {"size": (width, height), "boxes": tuple(boxes)}


def _plain_page_box(tool, source, page):
    """Use only the coordinate system already supported by the viewer."""
    meta = bounded_tool_output(
        [tool, "-f", str(page), "-l", str(page), "-box", str(source)],
        max_output=16 * 1024, timeout=2,
        unavailable_code="pdf_extractor_unavailable", failure_code="pdf_text_unavailable",
        timeout_code="read_aloud_timeout",
    ).decode("ascii", "replace")
    prefix = rf"^Page[ \t]+{page}[ \t]+"
    angles = re.findall(prefix + r"rot:[ \t]+(-?[0-9]+)[ \t]*$", meta, re.M)
    if angles != ["0"]:
        return None
    boxes = []
    coordinate = r"(-?[0-9]+(?:\.[0-9]+)?)"
    for label in ("MediaBox", "CropBox"):
        matches = re.findall(prefix + label + r":\s+" + r"[ \t]+".join([coordinate] * 4)
                             + r"[ \t]*$", meta, re.M)
        if len(matches) != 1:
            return None
        boxes.append(tuple(map(float, matches[0])))
    if boxes[0] != boxes[1] or boxes[0][:2] != (0, 0):
        return None
    return boxes[0][2:]


def native_pdf_highlight(source: Path, page: int, query: str):
    """Call only for a verified private staged source. Missing geometry is ordinary."""
    if type(page) is not int or not 1 <= page <= MAX_PDF_INSPECT_PAGES:
        return None
    if not isinstance(query, str) or not 1 <= len(query) <= 120:
        return None
    words = _tokens(query)
    if not 1 <= len(words) <= 12:
        return None
    tool = shutil.which("pdftotext")
    info_tool = shutil.which("pdfinfo")
    if tool is None or info_tool is None:
        return None
    try:
        expected = _plain_page_box(info_tool, source, page)
        if expected is None:
            return None
        # Keep geometric work deliberately scoped to one physical page.
        body = bounded_tool_output(
            [tool, "-f", str(page), "-l", str(page), "-enc", "UTF-8", "-bbox-layout", "-cropbox", str(source), "-"],
            max_output=MAX_GEOMETRY_BYTES, timeout=4,
            unavailable_code="pdf_extractor_unavailable", failure_code="pdf_text_unavailable",
            timeout_code="read_aloud_timeout",
        )
        result = _unique_rectangles(body, words)
        if result is None or any(abs(x - y) > 0.02 for x, y in zip(expected, result["size"])):
            return None
        return result
    except (ReadAloudError, OSError, ValueError, KeyError, ET.ParseError, DefusedXmlException):
        return None

MAX_HIGHLIGHT_PREVIEW_SIDE = 1000
MAX_HIGHLIGHT_PREVIEW_BYTES = 4 * 1024 * 1024


def render_highlight_page(source: Path, page: int, query: str):
    """Render the one native page and geometry together; no temporary image output."""
    geometry = native_pdf_highlight(source, page, query)
    renderer = shutil.which("pdftoppm")
    if geometry is None or renderer is None:
        return None
    try:
        png = bounded_tool_output(
            [renderer, "-f", str(page), "-l", str(page), "-singlefile", "-cropbox",
             "-scale-to", str(MAX_HIGHLIGHT_PREVIEW_SIDE), "-png", str(source)],
            max_output=MAX_HIGHLIGHT_PREVIEW_BYTES, timeout=5,
            unavailable_code="pdf_extractor_unavailable", failure_code="pdf_text_unavailable",
            timeout_code="read_aloud_timeout",
        )
    except (ReadAloudError, OSError):
        return None
    if len(png) < 33 or not png.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"):
        return None
    px_width, px_height = unpack_from(">II", png, 16)
    width, height = geometry["size"]
    if (not 0 < px_width <= MAX_HIGHLIGHT_PREVIEW_SIDE or not 0 < px_height <= MAX_HIGHLIGHT_PREVIEW_SIDE
            or abs(px_width - px_height * width / height) > 2):
        return None
    return png, geometry

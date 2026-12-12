"""Bounded storage reads and local text extraction for Reader speech."""
from __future__ import annotations

from codecs import BOM_UTF16_BE, BOM_UTF16_LE, BOM_UTF32_BE, BOM_UTF32_LE
from contextlib import contextmanager, nullcontext
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO, Iterator

from .private_read_aloud import ReadAloudError
from .v2.contracts import LogicalObjectId, StoragePort

MAX_READ_ALOUD_PDF_MIB = 64
MAX_READ_ALOUD_PDF_BYTES = MAX_READ_ALOUD_PDF_MIB * 1024 * 1024
MAX_READ_ALOUD_TEXT_BYTES = 256 * 1024
# Text length alone is not an audio-duration guarantee. Keep each interactive TXT turn
# well below the general 5,000-character ceiling to avoid oversized WAV responses.
MAX_READ_ALOUD_TEXT_SECTION_CHARS = 1200
MAX_PDF_STDOUT_BYTES = 256 * 1024
MAX_PDF_INSPECT_PAGES = 10_000
MAX_PDF_FIND_WINDOW = 32
MAX_PDF_FIND_BYTES = 1024 * 1024
_PDF_TIMEOUT_SECONDS = 6
_PDF_STAGE_SECONDS = 10
_PDF_PARSER_ENV_KEYS = (
    "PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LANG", "LC_ALL",
    "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH",
)
_PYTHON_PDF_PAGE_SCRIPT = r"""
import sys

try:
    import resource
except ImportError:
    pass
else:
    try:
        memory_limit = 512 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
    except (AttributeError, OSError, ValueError):
        pass
    try:
        resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    except (AttributeError, OSError, ValueError):
        pass

from pypdf import PdfReader

limit = int(sys.argv[1])
page_number = int(sys.argv[2])
reader = PdfReader(sys.stdin.buffer, strict=True)
if len(sys.argv) == 4:
    final_page = int(sys.argv[3])
    count = len(reader.pages) if not reader.is_encrypted else 0
    if not 1 <= page_number <= min(count, 10_000) or not page_number <= final_page < page_number + 32:
        sys.stdout.buffer.write(b"0\n")
        raise SystemExit(0)
    upper = min(count, final_page, 10_000)
    output = sys.stdout.buffer
    output.write(str(min(count, 10_000)).encode("ascii") + b"\n")
    written = 6
    def put_window(encoded):
        global written
        if written + len(encoded) > limit:
            output.write(b"x" * (limit + 1))
            output.flush()
            raise SystemExit(2)
        output.write(encoded)
        written += len(encoded)
    def collect_window(text, *_args):
        put_window(text.replace("\f", " ").encode("utf-8", errors="replace"))
    for index in range(page_number - 1, upper):
        reader.pages[index].extract_text(visitor_text=collect_window)
        put_window(b"\x0c")
    raise SystemExit(0)
if not reader.is_encrypted and page_number == 0:
    sys.stdout.buffer.write(str(len(reader.pages)).encode("ascii"))
    raise SystemExit(0)
if reader.is_encrypted or not 1 <= page_number <= min(10_000, len(reader.pages)):
    sys.stdout.buffer.write(b"\x00")
    raise SystemExit(0)

output = sys.stdout.buffer
output.write(b"\x01")
written = 0

def collect(text, *_args):
    global written
    encoded = text.encode("utf-8", errors="replace")
    if written + len(encoded) > limit:
        output.write(b"x" * (limit + 2))
        output.flush()
        raise SystemExit(2)
    output.write(encoded)
    written += len(encoded)

reader.pages[page_number - 1].extract_text(visitor_text=collect)
"""


class _VerifiedCopyTarget:
    def __init__(self, stream: BinaryIO, maximum: int, expected_size: int, deadline: float | None):
        self.stream = stream
        self.maximum = maximum
        self.expected_size = expected_size
        self.deadline = deadline
        self.size = 0
        self.digest = hashlib.sha256()
        self.error: ReadAloudError | None = None

    def check_deadline(self) -> None:
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.error = ReadAloudError("pdf_source_timeout", 503)
            raise self.error

    def write(self, data: bytes) -> int:
        self.check_deadline()
        total = self.size + len(data)
        if total > self.maximum:
            self.error = ReadAloudError("document_too_large", 413)
        elif total > self.expected_size:
            self.error = ReadAloudError("document_changed", 409)
        if self.error:
            raise self.error
        try:
            if self.stream.write(data) != len(data):
                raise OSError("incomplete Reader staging write")
        except OSError as exc:
            self.error = ReadAloudError("pdf_stage_unavailable", 503)
            raise self.error from exc
        self.digest.update(data)
        self.size = total
        return len(data)


def copy_verified_reader_source(
    storage: StoragePort, document: dict[str, Any], stream: BinaryIO, maximum: int, *,
    expected_location: str = "", deadline: float | None = None,
) -> None:
    object_id = LogicalObjectId(str(document["document_id"]))
    expected = str(document.get("sha256") or document.get("content_sha256") or "").strip().casefold()
    before = storage.stat(object_id)
    if not before.ok:
        raise ReadAloudError("document_unavailable", 404)
    if expected_location and before.value.location.relative_path != expected_location:
        raise ReadAloudError("document_unavailable", 404)
    if before.value.size > maximum:
        raise ReadAloudError("document_too_large", 413)
    if not expected:
        raise ReadAloudError("document_changed", 409)
    # Bytes written before StoragePort reports success are provisional: no consumer sees them.
    target = _VerifiedCopyTarget(stream, maximum, before.value.size, deadline)
    target.check_deadline()
    result = storage.copy_verified_to(object_id, target)
    # Some adapters map a writer exception to their generic StoragePort error.
    if target.error is not None:
        raise target.error
    target.check_deadline()
    if not result.ok:
        raise ReadAloudError("document_unavailable", 404)
    if result.value != before.value or target.size != before.value.size or target.digest.hexdigest() != expected:
        raise ReadAloudError("document_changed", 409)


def verified_speech_source(
    storage: StoragePort, document: dict[str, Any], maximum: int, *, expected_location: str = "",
) -> bytes:
    with io.BytesIO() as target:
        copy_verified_reader_source(storage, document, target, maximum, expected_location=expected_location)
        return target.getvalue()


@contextmanager
def staged_speech_pdf(storage: StoragePort, document: dict[str, Any], maximum: int) -> Iterator[Path]:
    """Supply a single verified, seekable file to Poppler; never materialize the PDF in Python."""
    deadline = time.monotonic() + _PDF_STAGE_SECONDS
    try:
        with tempfile.TemporaryDirectory(prefix="simpleoffice-private-pdf-") as directory:
            source = Path(directory) / "source.pdf"
            with open(source, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as target:
                copy_verified_reader_source(storage, document, target, maximum, deadline=deadline)
            # Opening by pathname lets Poppler seek rather than buffering stdin as a stream.
            yield source
    except OSError as exc:
        raise ReadAloudError("pdf_stage_unavailable", 503) from exc


def plain_text_sections(payload: bytes) -> list[str]:
    # The UTF-32 LE marker starts with UTF-16 LE's marker. Reject both
    # UTF-32 signatures before considering explicitly marked UTF-16.
    if payload.startswith((BOM_UTF32_LE, BOM_UTF32_BE)):
        raise ReadAloudError("invalid_text", 422)
    codec = "utf-16" if payload.startswith((BOM_UTF16_LE, BOM_UTF16_BE)) else "utf-8-sig"
    try:
        text = payload.decode(codec, errors="strict")
    except UnicodeError as exc:
        raise ReadAloudError("invalid_text", 422) from exc
    if any(ord(char) < 32 and char not in "\t\r\n" for char in text) or "\x7f" in text:
        raise ReadAloudError("invalid_text", 422)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    sections = []
    start = 0
    while start < len(text):
        end = min(start + MAX_READ_ALOUD_TEXT_SECTION_CHARS, len(text))
        if end < len(text):
            boundary = max(text.rfind(char, start + MAX_READ_ALOUD_TEXT_SECTION_CHARS // 2, end) for char in ("\n", " ", "\t"))
            if boundary >= 0:
                end = boundary + 1
        sections.append(text[start:end])
        start = end
    return sections or [""]


def bounded_tool_output(
    command: list[str], *, payload: bytes | None = None, input_path: Path | None = None,
    max_output: int, timeout: float,
    unavailable_code: str, failure_code: str, timeout_code: str, failure_status: int = 422,
    overflow_code: str = "too_much_text", env: dict[str, str] | None = None,
) -> bytes:
    """Run a selected local tool with optional private stdin, bounded output and no diagnostics."""
    if timeout <= 0:
        raise ReadAloudError(timeout_code, 503)
    if payload is not None and input_path is not None:
        raise ValueError("choose either a payload or an input path")
    if input_path is not None:
        input_file = input_path.open("rb")
    else:
        input_file = tempfile.TemporaryFile(mode="w+b") if payload is not None else nullcontext(subprocess.DEVNULL)
    with input_file as source:
        if payload is not None:
            assert not isinstance(source, int)
            source.write(payload)
            source.seek(0)
        try:
            process = subprocess.Popen(
                command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=env, close_fds=True,
            )
        except OSError as exc:
            raise ReadAloudError(unavailable_code, 503) from exc
        with process:
            output = bytearray()
            overflow = threading.Event()
            read_failed = threading.Event()
            assert process.stdout is not None

            def collect() -> None:
                try:
                    while block := process.stdout.read(8192):
                        if len(output) + len(block) > max_output:
                            overflow.set()
                            process.kill()
                            return
                        output.extend(block)
                except OSError:
                    read_failed.set()

            thread = threading.Thread(target=collect, daemon=True)
            thread.start()
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.wait(timeout=2)
                thread.join(timeout=1)
                raise ReadAloudError(timeout_code, 503) from exc
            thread.join(timeout=1)
            if overflow.is_set():
                raise ReadAloudError(overflow_code, 413)
            if read_failed.is_set() or thread.is_alive() or process.returncode != 0:
                raise ReadAloudError(failure_code, failure_status)
    return bytes(output)


def _python_pdf_tool(source: Path, page: int, output_limit: int, last_page: int | None = None) -> bytes:
    """Parse a verified staged PDF in a separate process with bounded work."""
    with source.open("rb") as stream:
        if os.fstat(stream.fileno()).st_size > MAX_READ_ALOUD_PDF_BYTES:
            raise ReadAloudError("document_too_large", 413)
        if stream.read(5) != b"%PDF-":
            raise ReadAloudError("pdf_text_unavailable", 422)
    command = [sys.executable, "-c", _PYTHON_PDF_PAGE_SCRIPT,
               str(MAX_PDF_STDOUT_BYTES if last_page is None else output_limit), str(page)]
    if last_page is not None:
        command.append(str(last_page))
    return bounded_tool_output(
        command, input_path=source, max_output=output_limit, timeout=_PDF_TIMEOUT_SECONDS,
        unavailable_code="pdf_extractor_unavailable", failure_code="pdf_text_unavailable",
        timeout_code="read_aloud_timeout",
        env={**{key: os.environ[key] for key in _PDF_PARSER_ENV_KEYS if key in os.environ},
             "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"},
    )


def pdf_page_count(source: Path, *, embedded_android: bool = False) -> int:
    """Count pages in the bounded worker; never trust a page count from the requester."""
    if embedded_android or not sys.executable:
        raise ReadAloudError("pdf_extractor_unavailable", 503)
    try:
        count = _python_pdf_tool(source, 0, 12)
    except OSError as exc:
        raise ReadAloudError("pdf_text_unavailable", 422) from exc
    if not count.isdigit() or not 1 <= (pages := int(count)) <= MAX_PDF_INSPECT_PAGES:
        raise ReadAloudError("pdf_text_unavailable", 422)
    return pages


def _python_pdf_page_text(source: Path, page: int) -> str:
    """Extract PDF text in a disposable time-bounded process with POSIX resource limits."""
    if type(page) is not int or not 1 <= page <= MAX_PDF_INSPECT_PAGES:
        raise ReadAloudError("invalid_page", 404)
    try:
        response = _python_pdf_tool(source, page, MAX_PDF_STDOUT_BYTES + 1)
        if response == b"\x00":
            raise ReadAloudError("invalid_page", 404)
        if not response.startswith(b"\x01"):
            raise ReadAloudError("pdf_text_unavailable", 422)
        return _normalize_pdf_page_text(response[1:].decode("utf-8", errors="replace"))
    except ReadAloudError:
        raise
    except Exception as exc:
        raise ReadAloudError("pdf_text_unavailable", 422) from exc


def pdf_page_text(source: Path, page: int, *, embedded_android: bool = False) -> str:
    tool = shutil.which("pdftotext")
    if not tool:
        # Chaquopy embeds CPython; sys.executable is not a standalone interpreter.
        if embedded_android or not sys.executable:
            raise ReadAloudError("pdf_extractor_unavailable", 503)
        return _python_pdf_page_text(source, page)
    text = bounded_tool_output(
        [tool, "-f", str(page), "-l", str(page), "-enc", "UTF-8", str(source), "-"],
        max_output=MAX_PDF_STDOUT_BYTES, timeout=_PDF_TIMEOUT_SECONDS,
        unavailable_code="pdf_extractor_unavailable", failure_code="pdf_text_unavailable",
        timeout_code="read_aloud_timeout",
    ).decode("utf-8", errors="replace")
    return _normalize_pdf_page_text(text)


def pdf_find_window(source: Path, start_page: int, *, embedded_android: bool = False) -> tuple[int, list[str]]:
    """Extract one bounded range, preserving blank pages and their numbers."""
    if type(start_page) is not int or not 1 <= start_page <= MAX_PDF_INSPECT_PAGES:
        raise ReadAloudError("invalid_page", 404)
    if embedded_android or not sys.executable:
        raise ReadAloudError("pdf_extractor_unavailable", 503)
    last_page = min(MAX_PDF_INSPECT_PAGES, start_page + MAX_PDF_FIND_WINDOW - 1)
    response = _python_pdf_tool(source, start_page, MAX_PDF_FIND_BYTES, last_page)
    count, sep, body = response.partition(b"\n")
    if not sep or not count.isdigit() or len(count) > 5:
        raise ReadAloudError("pdf_text_unavailable", 422)
    total = int(count)
    if not start_page <= total <= MAX_PDF_INSPECT_PAGES:
        raise ReadAloudError("invalid_page", 404)
    pages = body.split(b"\x0c")
    if len(pages) != min(total, last_page) - start_page + 2 or pages[-1] != b"":
        raise ReadAloudError("pdf_text_unavailable", 422)
    return total, [page.decode("utf-8", errors="replace") for page in pages[:-1]]


def _normalize_pdf_page_text(text: str) -> str:
    """Keep the page separator stable across pdftotext and pypdf extractors."""
    if not text or text.endswith("\n"):
        return text
    return text + "\n"

"""Bounded large RAW extension of the existing SPG2 GRID frame.

This module is deliberately not wired to HTTP or the small/offline decoder.
All input and output are private regular-file staging streams owned by the
caller; the source's exact size and digest come from its authorized revision.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryFile
from threading import BoundedSemaphore, Lock
from typing import BinaryIO

from tools import phasegrid_codec

from . import phase_archive, simpleoffice_file
from .v2.contracts import StoragePort, StoredObject

LARGE_RAW_LIMIT = 150 * 1024 * 1024
CHUNK_BYTES = 1024 * 1024
# Magic + outer hash + GRID + name length + at most 255 UTF-8 bytes
# + existing SPG1 header (without magic) + RAW method byte.
MAX_OVERHEAD = phase_archive.OVERHEAD + 1 + 255 + phasegrid_codec.HEADER.size - 4 + 1
MAX_FRAME_BYTES = LARGE_RAW_LIMIT + MAX_OVERHEAD
_HANDOFF_SLOT = BoundedSemaphore(1)
_HEX_DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)


class LargeRawBusy(RuntimeError):
    """The independent large archive handoff slot is still held."""


@dataclass(frozen=True)
class LargeRawArchiveInfo:
    filename: str
    original_size: int
    original_sha256: str
    archive_size: int
    archive_sha256: str
    mode: str = "raw"  # No compression or inferred rival measurements.


def _size_ok(size: int) -> bool:
    # Do not broaden or silently use this compatibility path for small modes.
    return type(size) is int and phase_archive.SINGLE_LIMIT < size <= LARGE_RAW_LIMIT


def _regular(stream: BinaryIO) -> os.stat_result:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("large raw archive requires regular staging files")
    return info


def _identity(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _destination(source_info: os.stat_result, output: BinaryIO) -> None:
    output.flush()
    info = _regular(output)
    if (source_info.st_dev, source_info.st_ino) == (info.st_dev, info.st_ino):
        raise ValueError("source and output must be distinct staging files")
    if info.st_size != 0:
        raise ValueError("output must be an empty staging file")
    output.seek(0)


def _clear(output: BinaryIO) -> None:
    output.seek(0)
    output.truncate(0)
    output.flush()


def _write(output: BinaryIO, data: bytes | memoryview) -> None:
    if output.write(data) != len(data):
        raise OSError("incomplete archive staging write")


def _read_exact(source: BinaryIO, size: int) -> bytes:
    # All callers request a small fixed header or at most CHUNK_BYTES.
    value = source.read(size)
    if len(value) != size:
        raise ValueError("truncated raw archive")
    return value


def _copy_body(source: BinaryIO, output: BinaryIO | None, size: int, *digests) -> None:
    left = size
    while left:
        chunk = _read_exact(source, min(CHUNK_BYTES, left))
        for digest in digests:
            digest.update(chunk)
        if output is not None:
            _write(output, chunk)
        left -= len(chunk)
    if source.read(1):
        raise ValueError("unexpected trailing data")


def _read_frame(source: BinaryIO, output: BinaryIO | None = None) -> LargeRawArchiveInfo:
    info = _regular(source)
    if info.st_size > MAX_FRAME_BYTES or info.st_size <= phase_archive.SINGLE_LIMIT:
        raise ValueError("large raw archive size limit")
    source.seek(0)
    outer_header = _read_exact(source, 36)
    if outer_header[:4] != phase_archive.MAGIC:
        raise ValueError("expected SPG2")
    method_name_length = _read_exact(source, 2)
    if method_name_length[0] != phase_archive.GRID or not method_name_length[1]:
        raise ValueError("expected raw single-file GRID method")
    raw_name = _read_exact(source, method_name_length[1])
    try:
        name = raw_name.decode("utf-8", errors="strict")
    except UnicodeError as exc:
        raise ValueError("invalid archive filename") from exc
    if name != simpleoffice_file.safe_filename(name):
        raise ValueError("noncanonical archive filename")
    grid_header = _read_exact(source, phasegrid_codec.HEADER.size - 4)
    magic, size, expected_original, tables = phasegrid_codec.HEADER.unpack(phasegrid_codec.MAGIC + grid_header)
    symbol = _read_exact(source, 1)
    if magic != phasegrid_codec.MAGIC or not _size_ok(size) or tables != 0 or symbol != bytes((phasegrid_codec.RAW,)):
        raise ValueError("only zero-table RAW large GRID frames are supported")
    prefix = method_name_length + raw_name + grid_header + symbol
    if info.st_size != len(outer_header) + len(prefix) + size:
        raise ValueError("raw frame length mismatch")

    outer_digest = hashlib.sha256(prefix)
    original_digest = hashlib.sha256()
    archive_digest = hashlib.sha256(outer_header + prefix)
    _copy_body(source, output, size, original_digest, outer_digest, archive_digest)
    if _identity(_regular(source)) != _identity(info):
        raise ValueError("staged archive changed")
    if outer_digest.digest() != outer_header[4:] or original_digest.digest() != expected_original:
        raise ValueError("raw archive digest mismatch")
    return LargeRawArchiveInfo(name, size, original_digest.hexdigest(), info.st_size, archive_digest.hexdigest())


def inspect_large_raw(source: BinaryIO) -> LargeRawArchiveInfo:
    """Verify exact framing and both hashes without allocating or extracting a file."""
    return _read_frame(source)


def encode_large_raw(source: BinaryIO, output: BinaryIO, *, size: int,
                     sha256: str, filename: str) -> LargeRawArchiveInfo:
    """Encode an existing verified file as canonical SPG2 GRID/RAW, in chunks.

    The output must be a distinct, empty private staging file. It remains
    empty after any failure. The reported archive hash is of the actual
    staged bytes (re-read and independently checked).
    """
    if not _size_ok(size) or type(sha256) is not str or not _HEX_DIGEST.fullmatch(sha256):
        raise ValueError("invalid large raw source size or digest")
    source_info = _regular(source)
    if source_info.st_size != size:
        raise ValueError("staged source size mismatch")
    _destination(source_info, output)
    name = simpleoffice_file.safe_filename(filename).encode("utf-8")
    grid_header = phasegrid_codec.HEADER.pack(
        phasegrid_codec.MAGIC, size, bytes.fromhex(sha256), 0,
    )[4:]
    prefix = bytes((phase_archive.GRID, len(name))) + name + grid_header + bytes((phasegrid_codec.RAW,))
    try:
        source.seek(0)
        _write(output, phase_archive.MAGIC + bytes(32) + prefix)
        digest = hashlib.sha256()
        outer = hashlib.sha256(prefix)
        _copy_body(source, output, size, digest, outer)
        if _identity(_regular(source)) != _identity(source_info) or digest.hexdigest() != sha256:
            raise ValueError("staged source changed or digest mismatch")
        output.seek(4)
        _write(output, outer.digest())
        output.flush()
        result = inspect_large_raw(output)
        if result.original_size != size or result.original_sha256 != sha256:
            raise ValueError("staged archive verification failed")
        output.seek(0)
        return result
    except BaseException:
        _clear(output)
        raise


def decode_large_raw(source: BinaryIO, output: BinaryIO) -> LargeRawArchiveInfo:
    """Write verified RAW bytes to a distinct empty staging file only.

    The caller chooses the file, never the embedded filename. On error the
    output is cleared and no unverified content is returned.
    """
    _destination(_regular(source), output)
    try:
        result = _read_frame(source, output)
        output.flush()
        if _regular(output).st_size != result.original_size:
            raise ValueError("restored raw size mismatch")
        output.seek(0)
        return result
    except BaseException:
        _clear(output)
        raise


class LargeRawArchiveLease:
    """Verified private artifact with independent slot ownership until close.

    Intended for a future streaming response. Calls read(-1) are rejected;
    any requested chunk is capped. Closing the handoff itself releases the
    slot even when a response/file wrapper closes it after a partial read.
    """

    def __init__(self, stream: BinaryIO, info: LargeRawArchiveInfo):
        self._stream = stream
        self.info = info
        self._closed = False
        self._close_lock = Lock()

    @property
    def closed(self) -> bool:
        return self._closed

    def read(self, size: int = CHUNK_BYTES) -> bytes:
        if type(size) is not int or size < 0:
            raise ValueError("large archive reads must be bounded")
        return self._stream.read(min(size, CHUNK_BYTES))

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return self._stream.seek(offset, whence)

    def tell(self) -> int:
        return self._stream.tell()

    def fileno(self) -> int:
        return self._stream.fileno()

    def close(self) -> None:
        with self._close_lock:
            if not self._closed:
                self._closed = True
                try:
                    self._stream.close()
                finally:
                    _HANDOFF_SLOT.release()

    def __enter__(self) -> LargeRawArchiveLease:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def prepare_large_raw(source: BinaryIO, *, size: int, sha256: str, filename: str,
                      directory: Path | None = None) -> LargeRawArchiveLease:
    """Acquire one independent slot and hand off only a verified temp file.

    A future route must still stage via verified storage, validate access and
    the current revision again before delivery, and own this lease until the
    actual response closes; this function deliberately grants no access.
    """
    if not _size_ok(size):
        raise ValueError("large raw size limit")
    if not _HANDOFF_SLOT.acquire(blocking=False):
        raise LargeRawBusy("a large raw archive handoff is already active")
    output = None
    try:
        output = TemporaryFile(mode="w+b", dir=directory)
        info = encode_large_raw(source, output, size=size, sha256=sha256, filename=filename)
        return LargeRawArchiveLease(output, info)
    except BaseException:
        try:
            if output is not None:
                output.close()
        finally:
            _HANDOFF_SLOT.release()
        raise


class _LimitedStorageTarget:
    """Storage adapters may provide bigger chunks; never exceed size on disk."""

    def __init__(self, stream: BinaryIO, size: int):
        self.stream, self.remaining = stream, size

    def write(self, data: bytes) -> int:
        view = memoryview(data)
        if len(view) > self.remaining:
            raise ValueError("verified storage exceeded declared size")
        for start in range(0, len(view), CHUNK_BYTES):
            _write(self.stream, view[start:start + CHUNK_BYTES])
        self.remaining -= len(view)
        return len(view)


def prepare_verified_large_raw(
    storage: StoragePort, stored: StoredObject, *, sha256: str, filename: str,
    revalidate: Callable[[], tuple[StoredObject, str]], directory: Path | None = None,
) -> LargeRawArchiveLease:
    """Stage a revision using its authorized storage and then recheck access.

    The caller must first use the existing document-authorization boundary
    and pass its actor-specific storage, exact StoredObject and document
    digest. The mandatory revalidate callback must repeat that same access
    and revision check (not just stat a path). No HTTP route calls this yet.
    Both provisional staging files and the final handoff are covered by the
    independent slot from before copying until the returned lease closes.
    """
    if not _size_ok(stored.size) or not callable(revalidate) or type(sha256) is not str or not _HEX_DIGEST.fullmatch(sha256):
        raise ValueError("invalid authorized large raw source")
    if not _HANDOFF_SLOT.acquire(blocking=False):
        raise LargeRawBusy("a large raw archive handoff is already active")
    output = None
    try:
        with TemporaryFile(mode="w+b", dir=directory) as source:
            target = _LimitedStorageTarget(source, stored.size)
            copied = storage.copy_verified_range_to(
                stored.object_id, target, start=0, length=stored.size,
            )
            source.flush()
            if not copied.ok or copied.value != stored or target.remaining or _regular(source).st_size != stored.size:
                raise ValueError("authorized storage revision could not be verified")
            output = TemporaryFile(mode="w+b", dir=directory)
            info = encode_large_raw(source, output, size=stored.size, sha256=sha256, filename=filename)
        # Recheck access after potentially slow packing and before exposing the
        # handoff. A caller must not replace this with a cached authorization.
        current_stored, current_sha256 = revalidate()
        if current_stored != stored or current_sha256 != sha256:
            raise ValueError("authorized storage revision changed before handoff")
        return LargeRawArchiveLease(output, info)
    except BaseException:
        try:
            if output is not None:
                output.close()
        finally:
            _HANDOFF_SLOT.release()
        raise

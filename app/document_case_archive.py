"""Private, bounded ZIP generation for document cases."""
from __future__ import annotations

from pathlib import PurePosixPath
from tempfile import SpooledTemporaryFile
from threading import BoundedSemaphore
from zipfile import ZIP_DEFLATED, ZipFile

from .simpleoffice_file import safe_filename

ZIP_INPUT_LIMIT = 128 * 1024 * 1024
ZIP_SLOT = BoundedSemaphore(1)
MAX_MEMBER_NAME_BYTES = 255  # Same UTF-8 component limit as safe_filename().


class CaseArchiveChanged(ValueError):
    """The input no longer matches the accepted document version."""


class _BoundedMember:
    def __init__(self, sink, size: int):
        self.sink, self.size, self.written = sink, size, 0

    def write(self, data: bytes) -> int:
        if len(data) > self.size - self.written:
            raise OSError("case archive member exceeded its accepted size")
        written = self.sink.write(data)
        self.written += written
        return written


def _member_names(documents):
    names = [safe_filename(PurePosixPath(str(doc["last_path"])).name) for doc in documents]
    reserved = {name.casefold() for name in names}
    used = set()
    next_index = {}
    # There are fewer occupied names than candidates, even when originals already use " (n)".
    last_index = len(reserved) + len(names) + 1
    max_number_bytes = len(f" ({last_index})")
    for name in names:
        key = name.casefold()
        if key in used:
            suffix = PurePosixPath(name).suffix
            stem = name.removesuffix(suffix)
            suffix_bytes = len(suffix.encode("utf-8"))
            if suffix_bytes + max_number_bytes + len(stem[0].encode("utf-8")) > MAX_MEMBER_NAME_BYTES:
                # A pathological extension leaves no room for even the first stem character.
                stem, suffix, suffix_bytes = name, "", 0
            stem_bytes = stem.encode("utf-8")
            for index in range(next_index.get(name, 2), last_index + 1):
                number = f" ({index})"
                room = MAX_MEMBER_NAME_BYTES - suffix_bytes - len(number)
                candidate = stem_bytes[:room].decode("utf-8", "ignore") + number + suffix
                key = candidate.casefold()
                if key not in reserved and key not in used:
                    next_index[name] = index + 1
                    name = candidate
                    break
            else:
                raise OSError("no unique case archive member name")
        used.add(key)
        yield name


def build_case_zip(entries, storage):
    total = sum(stored.size for _, stored in entries)
    if not entries or any(stored.size < 0 for _, stored in entries) or total > ZIP_INPUT_LIMIT:
        raise ValueError("case archive has an invalid size")
    names = _member_names([doc for doc, _ in entries])
    out = SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b")
    try:
        with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
            for name, (_, stored) in zip(names, entries, strict=True):
                with archive.open(name, "w") as member:
                    target = _BoundedMember(member, stored.size)
                    copied = storage.copy_verified_to(stored.object_id, target)
                    if (not copied.ok or copied.value.version != stored.version
                            or copied.value.size != stored.size or target.written != stored.size):
                        raise CaseArchiveChanged
        out.seek(0)
        return out
    except BaseException:
        out.close()
        raise

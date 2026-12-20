"""Bounded, read-only ISO9660 layout probe; never mounts or executes an image."""

from dataclasses import dataclass
from io import BytesIO
import re
from typing import BinaryIO

_BLOCK = 2048
_MAX_DIRECTORY = 256 * 1024
_MAX_CONFIG = 64 * 1024
METADATA_WINDOW = 16 * 1024 * 1024
_PATHS = (("LIVE", "VMLINUZ"), ("LIVE", "INITRD.IMG"), ("LIVE", "FILESYSTEM.SQUASHFS"))
_CONFIGS = (("BOOT", "GRUB", "GRUB.CFG"), ("SYSLINUX", "SYSLINUX.CFG"),
            ("ISOLINUX", "ISOLINUX.CFG"))
_NAME = re.compile(rb"[A-Z0-9._-]{1,64}(?:;[0-9]{1,5})?")
_HINTS = (("toram", rb"(?<![\w-])toram(?:=\S+)?(?=\s|$)"),
          ("nomodeset", rb"(?<![\w-])nomodeset(?=\s|$)"),
          ("video", rb"(?<![\w-])video=\S+"))


class UnsupportedIso(ValueError):
    """The bounded preview cannot reliably describe this image."""


class MetadataWindowExceeded(UnsupportedIso):
    """The required metadata is outside the retained prefix."""


class IsoMetadataBuffer:
    """Accept full verification stream but keep only a bounded prefix in RAM."""

    def __init__(self, size: int, stream: BytesIO, *, window: int = METADATA_WINDOW):
        self.remaining = size
        self.stream = stream
        self.window = window

    def write(self, block: bytes) -> int:
        if len(block) > self.remaining:
            raise OSError("ISO changed size during preview")
        keep = min(len(block), max(0, self.window - self.stream.tell()))
        if keep:
            self.stream.write(memoryview(block)[:keep])
        self.remaining -= len(block)
        return len(block)


@dataclass(frozen=True)
class _Extent:
    start: int
    size: int
    directory: bool


@dataclass(frozen=True)
class IsoBootPreview:
    clonezilla_hint: bool
    files: tuple[tuple[str, int], ...]
    boot_hints: tuple[str, ...]
    more_config: bool = False


def _dual(data: bytes, offset: int, width: int) -> int:
    le = int.from_bytes(data[offset:offset + width], "little")
    if le != int.from_bytes(data[offset + width:offset + 2 * width], "big"):
        raise UnsupportedIso("inconsistent extent")
    return le


def _read(source: BinaryIO, limit: int, offset: int, count: int) -> bytes:
    if offset < 0 or count < 0 or offset + count > limit:
        raise UnsupportedIso("extent outside image")
    source.seek(offset)
    data = source.read(count)
    if len(data) != count:
        raise MetadataWindowExceeded("outside ISO preview window")
    return data


def _extent(record: bytes, limit: int) -> _Extent:
    if (len(record) < 34 or record[0] != len(record) or record[1]
            or record[26] or record[27] or record[25] & 0x80 or _dual(record, 28, 2) != 1):
        raise UnsupportedIso("unsupported directory record")
    start = _dual(record, 2, 4) * _BLOCK
    size = _dual(record, 10, 4)
    if not size or start < 16 * _BLOCK or start + size > limit:
        raise UnsupportedIso("invalid extent")
    return _Extent(start, size, bool(record[25] & 2))


def _root(source: BinaryIO, size: int) -> tuple[_Extent, int, bool]:
    descriptor = None
    for sector in range(16, 48):
        data = _read(source, size, sector * _BLOCK, _BLOCK)
        if data[1:7] != b"CD001\x01":
            raise UnsupportedIso("not a supported ISO9660 volume")
        if data[0] == 1:
            if descriptor is not None:
                raise UnsupportedIso("ambiguous primary volume")
            descriptor = data
        elif data[0] == 255:
            break
    else:
        raise UnsupportedIso("volume descriptors exceed preview limit")
    if (descriptor is None or _dual(descriptor, 128, 2) != _BLOCK
            or _dual(descriptor, 120, 2) != 1 or _dual(descriptor, 124, 2) != 1):
        raise UnsupportedIso("unsupported volume format")
    limit = _dual(descriptor, 80, 4) * _BLOCK
    if limit > size:
        raise UnsupportedIso("truncated volume")
    return (_extent(descriptor[156:156 + descriptor[156]], limit), limit,
            b"CLONEZILLA" in descriptor[40:72].upper())


def _entries(source: BinaryIO, limit: int, directory: _Extent) -> dict[str, bytes]:
    if not directory.directory or directory.size > _MAX_DIRECTORY:
        raise UnsupportedIso("directory exceeds preview scope")
    data = _read(source, limit, directory.start, directory.size)
    out = {}
    pos = 0
    while pos < len(data):
        length = data[pos]
        sector_end = min(len(data), ((pos // _BLOCK) + 1) * _BLOCK)
        if not length:
            pos = sector_end
            continue
        if length < 34 or pos + length > sector_end:
            raise UnsupportedIso("invalid directory record length")
        record = data[pos:pos + length]
        pos += length
        n = record[32]
        if not n or 33 + n > length:
            raise UnsupportedIso("invalid file identifier")
        name = record[33:33 + n]
        if not _NAME.fullmatch(name):
            continue
        key = name.partition(b";")[0].decode("ascii")
        if not record[25] & 2:
            # ISO9660 writers use a dot for an empty filename extension.
            key = key.removesuffix(".")
        if key in out:
            raise UnsupportedIso("ambiguous ISO path")
        out[key] = record
    return out


def inspect_iso(source: BinaryIO, size: int) -> IsoBootPreview:
    """Report known structural features, never trust, architecture or bootability."""
    root, limit, clonezilla = _root(source, size)
    directories: dict[tuple[str, ...], dict[str, bytes]] = {(): _entries(source, limit, root)}

    def find(path: tuple[str, ...]) -> _Extent | None:
        for i in range(1, len(path)):
            prefix = path[:i]
            if prefix not in directories:
                record = directories[path[:i - 1]].get(path[i - 1])
                if record is None:
                    return None
                entry = _extent(record, limit)
                if not entry.directory:
                    return None
                directories[prefix] = _entries(source, limit, entry)
        record = directories[path[:-1]].get(path[-1])
        if record is None:
            return None
        entry = _extent(record, limit)
        return entry if not entry.directory else None

    known = []
    hints = set()
    for path in _PATHS:
        entry = find(path)
        if entry:
            known.append(("/" + "/".join(path).lower(), entry.size))
    more_config = False
    for path in _CONFIGS:
        try:
            entry = find(path)
            if not entry:
                continue
            if entry.size > _MAX_CONFIG:
                more_config = True
                continue
            data = _read(source, limit, entry.start, entry.size)
        except MetadataWindowExceeded:
            more_config = True
            continue
        else:
            if b"\x00" not in data:
                clonezilla |= b"clonezilla" in data.lower()
                hints.update(name for name, pattern in _HINTS if re.search(pattern, data))
    return IsoBootPreview(clonezilla and len(known) == len(_PATHS), tuple(known), tuple(sorted(hints)), more_config)

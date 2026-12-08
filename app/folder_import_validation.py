"""Validate a multipart folder-import batch before creating storage objects."""
from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", re.I)
_SOURCE_ID = re.compile(r"[0-9a-f]{64}")
MAX_RELATIVE_PATH_MANIFEST_BYTES = 400_000
MAX_SOURCE_ID_MANIFEST_BYTES = 100_000
MAX_FOLDER_IMPORT_DEPTH = 64
MAX_SOURCE_MODIFIED_MANIFEST_BYTES = 32_000
MIN_SOURCE_MODIFIED_MS = -62_135_596_800_000
MAX_SOURCE_MODIFIED_MS = 253_402_300_799_999


def stable_source_folder_id(actor: str, source_identity: str, source_path: str) -> str:
    """Derive a per-user Smart View ID without persisting a raw device identifier."""
    if (
        not isinstance(actor, str) or not actor
        or not isinstance(source_identity, str) or not _SOURCE_ID.fullmatch(source_identity)
        or not isinstance(source_path, str) or not source_path
    ):
        raise ValueError("Ungültige Herkunftsidentität")
    namespace = uuid5(
        NAMESPACE_URL,
        f"simpleoffice4me-folder-origin:{actor}:{source_identity}",
    )
    return uuid5(namespace, source_path).hex


def decode_relative_path_manifest(value: object, expected_count: int) -> tuple[list[str] | None, str | None]:
    """Decode one bounded form field instead of one multipart field per path."""
    if not isinstance(value, str):
        return None, "Ordnerimport unvollständig: Dateipfade fehlen."
    try:
        if len(value.encode("utf-8")) > MAX_RELATIVE_PATH_MANIFEST_BYTES:
            return None, "Pfadliste ist zu groß. Bitte einen kleineren Ordnerstapel auswählen."
        paths = json.loads(value)
    except (ValueError, RecursionError):
        return None, "Ordnerimport unvollständig: Dateipfade sind ungültig."
    if (
        not isinstance(paths, list)
        or len(paths) != expected_count
        or any(not isinstance(path, str) for path in paths)
    ):
        return None, "Ordnerimport unvollständig: Dateipfade fehlen."
    return paths, None


def decode_source_identity_manifest(value: object, expected_count: int) -> tuple[list[str] | None, str | None]:
    """Decode optional opaque folder identities aligned with uploaded files."""
    if value in (None, ""):
        return [""] * expected_count, None
    if not isinstance(value, str):
        return None, "Ordnerimport unvollständig: Herkunfts-IDs sind ungültig."
    try:
        if len(value.encode("utf-8")) > MAX_SOURCE_ID_MANIFEST_BYTES:
            return None, "Herkunfts-ID-Liste ist zu groß. Bitte einen kleineren Ordnerstapel auswählen."
        identities = json.loads(value)
    except (ValueError, RecursionError):
        return None, "Ordnerimport unvollständig: Herkunfts-IDs sind ungültig."
    if (
        not isinstance(identities, list)
        or len(identities) != expected_count
        or any(
            not isinstance(identity, str)
            or identity and not _SOURCE_ID.fullmatch(identity)
            for identity in identities
        )
    ):
        return None, "Ordnerimport unvollständig: Herkunfts-IDs fehlen oder sind ungültig."
    return identities, None


def parse_imported_at(value: object) -> datetime | None:
    """Return a bounded, timezone-aware import timestamp representable in UTC."""
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is not None:
            return parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        pass
    return None


def valid_source_modified_ms(value: object) -> bool:
    """Optional client-reported Unix milliseconds in the supported UTC date range."""
    return value is None or (
        isinstance(value, int) and not isinstance(value, bool)
        and MIN_SOURCE_MODIFIED_MS <= value <= MAX_SOURCE_MODIFIED_MS
    )


def decode_source_modified_manifest(value: object, expected_count: int) -> tuple[list[int | None] | None, str | None]:
    """Decode one bounded optional timestamp per uploaded file, in upload order."""
    if value in (None, ""):
        return [None] * expected_count, None
    error = "Ordnerimport unvollständig: Dateiänderungszeiten sind ungültig."
    if not isinstance(value, str):
        return None, error
    try:
        if len(value.encode("utf-8")) > MAX_SOURCE_MODIFIED_MANIFEST_BYTES:
            return None, error
        values = json.loads(value)
    except (ValueError, RecursionError):
        return None, error
    if (
        not isinstance(values, list) or len(values) != expected_count
        or any(not valid_source_modified_ms(item) for item in values)
    ):
        return None, error
    return values, None


def validate_source_identity_groups(relative_paths: list[str], source_ids: list[str]) -> str | None:
    """A directory root must not carry conflicting identities in one batch."""
    if len(relative_paths) != len(source_ids):
        return "Ordnerimport unvollständig: Herkunfts-IDs passen nicht zu den Dateipfaden."
    identities_by_root: dict[str, str] = {}
    for path, source_id in zip(relative_paths, source_ids):
        root_name = path.replace(chr(92), "/").split("/", 1)[0].casefold()
        if root_name in identities_by_root and identities_by_root[root_name] != source_id:
            return "Eine Ordnerquelle enthält widersprüchliche Herkunfts-IDs."
        identities_by_root[root_name] = source_id
    return None


def _invalid_segment(segment: str) -> bool:
    try:
        encoded_size = len(segment.encode("utf-8"))
    except UnicodeEncodeError:
        return True
    return (
        not segment
        or segment in (".", "..")
        or segment.rstrip(" .") != segment
        or encoded_size > 255
        or ":" in segment
        or len(segment) > 255
        or any(ord(char) < 32 for char in segment)
        or unicodedata.normalize("NFC", segment) != segment
        or bool(_RESERVED.fullmatch(segment))
    )


def valid_stored_source_path(path: object, name: object) -> bool:
    """Require canonical, renderable relative provenance from a saved import."""
    if not isinstance(path, str) or not isinstance(name, str) or not path or len(path) > 4096:
        return False
    if "\\" in path or "\x7f" in path:
        return False
    segments = path.split("/")
    if len(segments) > MAX_FOLDER_IMPORT_DEPTH + 2 or name != segments[-1]:
        return False
    if any(_invalid_segment(segment) or segment[-1].isspace() for segment in segments):
        return False
    return len(path.encode("utf-8")) <= 4096


def _windows_reserved_segment(segment: str) -> bool:
    """Reject Windows device aliases and forbidden destination characters."""
    stem = segment.partition(".")[0].rstrip(" ").upper()
    return (
        any(char in '<>"|?*' for char in segment)
        or stem in {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
        or bool(re.fullmatch(r"(?:COM|LPT)[1-9\u00b9\u00b2\u00b3]", stem))
    )


def validate_upload_batch(files, relative_paths, *, folder_import: bool) -> str | None:
    if folder_import and any(not isinstance(path, str) or len(path) > 4096 for path in relative_paths):
        return "Relativer Ordnerpfad ist ungültig oder zu lang."
    if folder_import and len(relative_paths) != len(files):
        return "Ordnerimport unvollständig: Dateipfade fehlen."
    seen = set()
    directory_spellings: dict[str, str] = {}
    for index, item in enumerate(files):
        filename = item.filename.replace(chr(92), "/")
        if filename.startswith("/") or any(
            _invalid_segment(segment) for segment in filename.split("/")
        ):
            return "Ungültiger Dateiname im Import."
        if not folder_import:
            continue
        relative = relative_paths[index].replace(chr(92), "/")
        try:
            relative_size = len(relative.encode("utf-8"))
        except UnicodeEncodeError:
            return "Ungültiger relativer Ordnerpfad."
        if relative_size > 4096:
            return "Relativer Ordnerpfad ist zu lang."
        segments = relative.split("/")
        if len(segments) > MAX_FOLDER_IMPORT_DEPTH + 2:
            return "Die Ordnerstruktur ist zu tief verschachtelt."
        # Require the same canonical path that the saved provenance can display.
        # Keep legacy flat uploads and the normalized separator behavior unchanged.
        if not valid_stored_source_path(relative, filename.rsplit("/", 1)[-1]):
            return "Ungültiger relativer Ordnerpfad."
        if any(_windows_reserved_segment(segment) for segment in segments):
            return "Ungültiger relativer Ordnerpfad."
        key = relative.casefold()
        if key in seen:
            return "Doppelter Dateipfad im Ordnerimport."
        seen.add(key)
        # Preserve a single spelling for every case-insensitive directory identity.
        # Otherwise case-sensitive and case-insensitive stores disagree on the tree.
        parent = relative.rpartition("/")[0]
        while parent:
            if directory_spellings.setdefault(parent.casefold(), parent) != parent:
                return "Widersprüchliche Ordnerschreibweise im Ordnerimport."
            parent = parent.rpartition("/")[0]
    # A file cannot also be a directory needed by another file in this batch.
    # Check after collecting every path so the result is independent of order.
    for key in seen:
        parent = key.rpartition("/")[0]
        while parent:
            if parent in seen:
                return "Datei- und Ordnerpfad stehen im Ordnerimport im Konflikt."
            parent = parent.rpartition("/")[0]
    return None

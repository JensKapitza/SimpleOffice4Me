"""Streaming validation and copy identities for the generic library CSV importer."""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator, Mapping
import csv
from dataclasses import dataclass
import hashlib
import io
import json
import re
import unicodedata
import uuid

MAX_CSV_BYTES = 8 * 1024 * 1024
MAX_COLUMNS = 128
MAX_DATA_ROWS = 10_000
DELIMITERS = (",", ";", "\t")
LIMITS = {
    "copy_key": 160, "title": 300, "handwritten_title": 300, "isbn": 40,
    "authors": 400, "publisher": 240, "year": 40, "language": 50,
    "genre": 140, "series": 240, "series_number": 50, "description": 4000,
    "location": 240, "shelf_code": 100, "page_count": 20,
}
CSV_KEYSPACE = uuid.UUID("5a0b72aa-e76d-496b-a557-ed0cf684af8a")
OWNED_JSON_KEYSPACE = uuid.UUID("8bd230da-4761-4a91-92c1-2630e21c634c")
_SOURCE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_ISBN13 = re.compile(r"(?:978|979)[0-9]{10}")
_ISBN10 = re.compile(r"[0-9]{9}[0-9X]")


class CsvMigrationError(ValueError):
    """The file or its selected mapping cannot be processed safely."""


@dataclass(frozen=True)
class BookRow:
    first_line: int
    fields: dict[str, str]
    problem: str = ""

    def fingerprint(self) -> str:
        return _digest(self.fields)


def _digest(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _text(value: str) -> str:
    return unicodedata.normalize("NFC", value.strip())


def _checksum13(first_twelve: str) -> str:
    return str(-sum(int(digit) * (1 if index % 2 == 0 else 3)
                    for index, digit in enumerate(first_twelve)) % 10)


def _isbn(value: str) -> str:
    candidate = re.sub(r"[ -]", "", value).upper()
    if _ISBN13.fullmatch(candidate) and _checksum13(candidate[:12]) == candidate[-1]:
        return candidate
    if _ISBN10.fullmatch(candidate):
        suffix = 10 if candidate[-1] == "X" else int(candidate[-1])
        if (sum((10 - i) * int(digit) for i, digit in enumerate(candidate[:9])) + suffix) % 11 == 0:
            prefix = "978" + candidate[:9]
            return prefix + _checksum13(prefix)
    raise ValueError("invalid_isbn")


def _csv_reader(content: bytes, delimiter: str):
    if not isinstance(content, bytes) or not 0 < len(content) <= MAX_CSV_BYTES:
        raise CsvMigrationError("invalid_file_size")
    if delimiter not in DELIMITERS:
        raise CsvMigrationError("invalid_delimiter")
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise CsvMigrationError("invalid_encoding") from None
    if "\x00" in decoded:
        raise CsvMigrationError("invalid_encoding")
    return csv.reader(io.StringIO(decoded, newline=""), delimiter=delimiter, strict=True)


def _read_header(reader) -> tuple[str, ...]:
    try:
        header = tuple(_text(value) for value in next(reader, ()))
    except csv.Error:
        raise CsvMigrationError("malformed_csv") from None
    keys = {value.casefold() for value in header}
    if (not header or len(header) > MAX_COLUMNS or len(keys) != len(header)
            or any(not value or len(value) > 120 or "\n" in value or "\r" in value for value in header)):
        raise CsvMigrationError("invalid_header")
    return header


def csv_headers(content: bytes, delimiter: str = ",") -> tuple[str, ...]:
    return _read_header(_csv_reader(content, delimiter))


def preview_identity(content: bytes, delimiter: str, mapping: Mapping[str, str], source: str) -> str:
    """Bind preview and confirmation to the exact bytes and selected mapping."""
    if not isinstance(source, str) or not _SOURCE.fullmatch(source):
        raise CsvMigrationError("invalid_source")
    return _digest([hashlib.sha256(content).hexdigest(), delimiter, dict(mapping), source])


def book_rows(content: bytes, mapping: Mapping[str, str], delimiter: str = ",") -> Iterator[BookRow]:
    """Yield checked, metadata-only rows; malformed CSV aborts, never writes."""
    reader = _csv_reader(content, delimiter)
    header = _read_header(reader)
    columns = {value.casefold(): index for index, value in enumerate(header)}
    if "title" not in mapping or not mapping.keys() <= LIMITS.keys():
        raise CsvMigrationError("invalid_mapping")
    try:
        indices = {key: columns[_text(value).casefold()] for key, value in mapping.items()}
    except (KeyError, TypeError, AttributeError):
        raise CsvMigrationError("invalid_mapping") from None
    if len(set(indices.values())) != len(indices):
        raise CsvMigrationError("invalid_mapping")
    try:
        data_rows = 0
        while True:
            first_line = reader.line_num + 1
            raw = next(reader, None)
            if raw is None:
                return
            data_rows += 1
            if data_rows > MAX_DATA_ROWS:
                raise CsvMigrationError("too_many_rows")
            if not any(value.strip() for value in raw):
                continue
            if len(raw) != len(header):
                yield BookRow(first_line, {}, "column_count")
                continue
            fields = {key: value for key, index in indices.items() if (value := _text(raw[index]))}
            if not fields.get("title"):
                yield BookRow(first_line, {}, "missing_title")
                continue
            if any(len(value) > LIMITS[key] for key, value in fields.items()):
                yield BookRow(first_line, {}, "field_too_long")
                continue
            if any((ord(c) < 32 and (key != "description" or c not in "\r\n\t")) or ord(c) == 127
                   for key, value in fields.items() for c in value):
                yield BookRow(first_line, {}, "invalid_character")
                continue
            if fields.get("isbn"):
                try:
                    fields["isbn"] = _isbn(fields["isbn"])
                except ValueError:
                    yield BookRow(first_line, {}, "invalid_isbn")
                    continue
            yield BookRow(first_line, fields)
    except csv.Error:
        raise CsvMigrationError("malformed_csv") from None


def copy_identity(principal: str, source: str, row: BookRow, *, occurrence: int = 1,
                  keyspace: uuid.UUID = CSV_KEYSPACE) -> str:
    """Stable source key or exact mapped-row fingerprint with occurrence counter."""
    if not principal or not isinstance(source, str) or not _SOURCE.fullmatch(source) or row.problem or occurrence < 1:
        raise CsvMigrationError("invalid_copy_identity")
    source_key = row.fields.get("copy_key")
    key = ["source-key", source_key] if source_key else ["row", row.fingerprint(), occurrence]
    return str(uuid.uuid5(keyspace, _digest([principal, source, key])))


@dataclass(frozen=True)
class PlannedBook:
    row: BookRow
    identity: str = ""
    state: str = "invalid"


def import_plan(
    content: bytes,
    mapping: Mapping[str, str],
    principal: str,
    source: str,
    existing: Callable[[str], str | None],
    *,
    delimiter: str = ",",
    keyspace: uuid.UUID = CSV_KEYSPACE,
) -> Iterator[PlannedBook]:
    """Classify the whole input before yielding its first possible write.

    The callback is a read-only lookup by a scoped copy identity; the return
    value is the stored import fingerprint, not the current edited book data.
    """
    if not principal or not isinstance(source, str) or not _SOURCE.fullmatch(source):
        raise CsvMigrationError("invalid_copy_identity")
    fingerprints = {}
    conflicting = set()
    for row in book_rows(content, mapping, delimiter):
        key = row.fields.get("copy_key")
        if not row.problem and key:
            fingerprint = row.fingerprint()
            if fingerprints.setdefault(key, fingerprint) != fingerprint:
                conflicting.add(key)

    listed_keys = set()
    anonymous_counts: Counter[str] = Counter()
    for row in book_rows(content, mapping, delimiter):
        if row.problem:
            yield PlannedBook(row)
            continue
        key = row.fields.get("copy_key")
        if key in conflicting:
            yield PlannedBook(row, state="conflicting_source_key")
            continue
        fingerprint = row.fingerprint()
        if not key:
            anonymous_counts[fingerprint] += 1
        identity = copy_identity(principal, source, row, occurrence=anonymous_counts[fingerprint] if not key else 1,
                                 keyspace=keyspace)
        if key and key in listed_keys:
            yield PlannedBook(row, identity, "duplicate_source_key")
            continue
        if key:
            listed_keys.add(key)
        stored = existing(identity)
        state = "new" if stored is None else "already_imported" if stored == fingerprint else "changed_source_record"
        yield PlannedBook(row, identity, state)


def edition_identity(principal: str, source: str, entry: PlannedBook, *,
                     keyspace: uuid.UUID = CSV_KEYSPACE) -> tuple[str, str]:
    """Group copies of an ISBN in this source, without linking invisible inventory."""
    grouping = entry.row.fields.get("isbn", entry.identity)
    work = str(uuid.uuid5(keyspace, _digest(["work", principal, source, grouping])))
    edition = str(uuid.uuid5(keyspace, _digest(["edition", principal, source, grouping])))
    return work, edition

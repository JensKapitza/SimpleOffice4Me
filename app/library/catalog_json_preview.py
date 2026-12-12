"""Read-only adapter from the versioned own-catalog file to the migration preview."""
from __future__ import annotations

from dataclasses import replace
import csv
import hashlib
import hmac
import io
import json
from uuid import UUID

from ..object_store import ObjectStore
from .catalog import _is_book
from .catalog_export import CATALOG_VERSION, _IDENTITIES, _METADATA, _METADATA_V1_V2
from .migration_csv import (OWNED_JSON_KEYSPACE, CsvMigrationError, LIMITS, MAX_CSV_BYTES, MAX_DATA_ROWS,
                            preview_identity)
from .migration_service import commit_import, preview_import

FORMAT = "simpleoffice.library.owned-catalog"
_MAPPING = {field: field for field in ("copy_key", "title", *_METADATA, "location", "description")}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CsvMigrationError("duplicate_json_key")
        result[key] = value
    return result


def _check_text(value, field):
    if not isinstance(value, str) or len(value) > LIMITS[field]:
        raise CsvMigrationError("invalid_catalog_field")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise CsvMigrationError("invalid_encoding") from None
    if "\x00" in value:
        raise CsvMigrationError("invalid_encoding")
    return value


def _canonical_uuid(value):
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        return value == str(UUID(value))
    except ValueError:
        return False


def _row(book, version):
    required = {"source_id", "title", "metadata", "identities"}
    optional = {"location", "description"} if version >= 2 else {"location"}
    if not isinstance(book, dict) or not required <= book.keys() <= required | optional:
        raise CsvMigrationError("invalid_catalog_record")
    metadata, identities = book["metadata"], book["identities"]
    allowed_metadata = _METADATA_V1_V2 if version in (1, 2) else _METADATA
    if not isinstance(metadata, dict) or metadata.keys() - set(allowed_metadata):
        raise CsvMigrationError("invalid_catalog_metadata")
    if (not isinstance(identities, dict) or identities.keys() - set(_IDENTITIES)
            or any(not _canonical_uuid(value) for value in identities.values())):
        raise CsvMigrationError("invalid_catalog_identities")
    source_id = _check_text(book["source_id"], "copy_key")
    if not source_id.strip() or source_id != source_id.strip():
        raise CsvMigrationError("invalid_catalog_source_id")
    row = {"copy_key": source_id, "title": _check_text(book["title"], "title")}
    row.update({field: _check_text(value, field) for field, value in metadata.items()})
    if "location" in book:
        row["location"] = _check_text(book["location"], "location")
    if "description" in book:
        row["description"] = _check_text(book["description"], "description")
    return row


def _catalog_csv(content: bytes) -> bytes:
    if not isinstance(content, bytes) or not 0 < len(content) <= MAX_CSV_BYTES:
        raise CsvMigrationError("invalid_file_size")
    try:
        catalog = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_object)
    except CsvMigrationError:
        raise
    except (ValueError, RecursionError):
        raise CsvMigrationError("invalid_catalog_json") from None
    if (not isinstance(catalog, dict) or catalog.keys() != {"format", "version", "books"}
            or catalog["format"] != FORMAT or type(catalog["version"]) is not int or catalog["version"] not in (1, 2, CATALOG_VERSION)
            or not isinstance(catalog["books"], list)):
        raise CsvMigrationError("unsupported_catalog_format")
    if len(catalog["books"]) > MAX_DATA_ROWS:
        raise CsvMigrationError("too_many_rows")
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=_MAPPING)
    writer.writeheader()
    for book in catalog["books"]:
        writer.writerow(_row(book, catalog["version"]))
    return stream.getvalue().encode("utf-8")


def _source_scope(source: str) -> str:
    # Validate exactly like the existing migration flow. The source label is
    # not a trust boundary: the distinct UUID keyspace separates formats.
    preview_identity(b"", ",", {}, source)
    return "own-json.v1." + hashlib.sha256(source.encode()).hexdigest()[:48]


def _in_existing_catalog(root, actor, pending=None):
    store = ObjectStore(root)

    def classify(entry):
        if entry.state != "new":
            return entry
        copy_key = entry.row.fields["copy_key"]
        if _canonical_uuid(copy_key) and any(
            _is_book(item) for item in store.iter_owned_inventory(actor, object_id=copy_key)
        ):
            return replace(entry, state="already_in_own_catalog")
        if pending is not None:
            pending.append(entry.identity)
        return entry

    return classify


def plan_fingerprint(identities):
    return hashlib.sha256("\n".join(sorted(identities)).encode("ascii")).hexdigest()


def preview_catalog_json(root, content: bytes, actor: str, principal: str, source: str, *, pending=None):
    """Reuse the scoped migration planner, without binding shelf or foreign IDs."""
    return preview_import(root, _catalog_csv(content), _MAPPING, actor, principal,
                          _source_scope(source), keyspace=OWNED_JSON_KEYSPACE,
                          classify=_in_existing_catalog(root, actor, pending))


def add_catalog_json_copies(root, content: bytes, actor: str, principal: str, source: str, *, approved_plan=None):
    """Only add new private copies; this service does not authorize an HTTP write."""
    def approve_plan(entries):
        pending = [row.identity for row in entries if row.state == "new"]
        return not pending or hmac.compare_digest(approved_plan, plan_fingerprint(pending))

    return commit_import(root, _catalog_csv(content), _MAPPING, actor, principal,
                         _source_scope(source), keyspace=OWNED_JSON_KEYSPACE,
                         classify=_in_existing_catalog(root, actor),
                         approve_plan=approve_plan if approved_plan is not None else None)

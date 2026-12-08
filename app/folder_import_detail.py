"""Read-only display projection for an already authorized document."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .folder_import_validation import parse_imported_at, valid_source_modified_ms, valid_stored_source_path


def folder_import_detail(document: dict) -> dict | None:
    attributes = document.get("attributes")
    origin = attributes.get("folder_import_origin") if isinstance(attributes, dict) else None
    if not isinstance(origin, dict):
        return None
    path = origin.get("source_file_path")
    name = origin.get("source_file_name")
    if not valid_stored_source_path(path, name):
        return None

    modified_ms = origin.get("source_modified_ms")
    modified_at = None
    if modified_ms is not None and valid_source_modified_ms(modified_ms):
        modified_at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=modified_ms)

    # Match replay recovery: use the original index clock only for missing legacy fields.
    # Explicit invalid/unknown origin clocks remain unknown and are never overwritten.
    imported_at = parse_imported_at(origin.get("imported_at", document.get("first_seen_at")))

    return {"name": name, "path": path, "modified_at": modified_at, "imported_at": imported_at}

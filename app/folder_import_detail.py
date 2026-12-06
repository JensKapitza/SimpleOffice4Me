"""Read-only display projection for an already authorized document."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .folder_import_validation import valid_source_modified_ms


def folder_import_detail(document: dict) -> dict | None:
    attributes = document.get("attributes")
    origin = attributes.get("folder_import_origin") if isinstance(attributes, dict) else None
    if not isinstance(origin, dict):
        return None
    path = origin.get("source_file_path")
    name = origin.get("source_file_name")
    if (not isinstance(path, str) or not isinstance(name, str) or not path or len(path) > 4096
            or "\\" in path or any(ord(char) < 32 or ord(char) == 127 for char in path)
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or ":" in path.split("/", 1)[0] or name != path.rsplit("/", 1)[-1]):
        return None

    modified_ms = origin.get("source_modified_ms")
    modified_at = None
    if modified_ms is not None and valid_source_modified_ms(modified_ms):
        modified_at = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=modified_ms)

    raw_import_time = origin.get("imported_at")
    imported_at = None
    if isinstance(raw_import_time, str) and len(raw_import_time) <= 64:
        try:
            candidate = datetime.fromisoformat(raw_import_time)
            if candidate.utcoffset() is not None:
                imported_at = candidate.astimezone(UTC)
        except (ValueError, OverflowError):
            imported_at = None

    return {"name": name, "path": path, "modified_at": modified_at, "imported_at": imported_at}

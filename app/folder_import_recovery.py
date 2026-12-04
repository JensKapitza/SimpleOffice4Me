"""Safe idempotency checks for replayed folder-import files."""
from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import PurePosixPath
from tempfile import SpooledTemporaryFile
from typing import BinaryIO
from uuid import UUID, uuid5

from .v2.contracts import LogicalObjectId


class FolderImportProvenanceError(OSError):
    """The file may exist, but its required provenance is not confirmed."""


def _origin(metadata: dict):
    attributes = metadata.get("attributes", {})
    return attributes.get("folder_import_origin") if isinstance(attributes, dict) else attributes


def _compatible_origin(origin, expected: dict) -> bool:
    return origin is None or (
        isinstance(origin, dict)
        and all(origin.get(key) == expected[key] for key in ("import_id", "source_path"))
        and origin.get("source_identity", "") == expected.get("source_identity", "")
        and all(key not in origin or origin[key] == expected[key]
                for key in ("source_file_path", "source_file_name"))
    )


def _verified_origin(origin, expected: dict) -> bool:
    return (
        isinstance(origin, dict) and _compatible_origin(origin, expected)
        and all(origin.get(key) == value for key, value in expected.items())
    )


def _import_time(metadata: dict, origin: dict | None) -> str | None:
    """Use the original indexed import time, never the retry time."""
    value = origin.get("imported_at") if origin and "imported_at" in origin else metadata.get("first_seen_at")
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.utcoffset() is not None else None


def persist_folder_import_origin(store, metadata: dict, expected: dict | None, actor: str, logger) -> dict:
    """Confirm persistent provenance without rewriting an already complete replay."""
    if expected is None:
        return metadata
    origin = _origin(metadata)
    if not _compatible_origin(origin, expected):
        raise FolderImportProvenanceError("conflicting folder import provenance")
    imported_at = _import_time(metadata, origin)
    if imported_at is not None:
        expected = {**expected, "imported_at": imported_at}
    if _verified_origin(origin, expected):
        return metadata
    try:
        store.update_metadata(
            metadata["document_id"],
            attributes={"folder_import_origin": {**(origin or {}), **expected}},
            author=actor,
        )
        confirmed = store.get_document(metadata["document_id"])
        if not _verified_origin(_origin(confirmed), expected):
            raise ValueError("unconfirmed folder import provenance")
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning(
            "Folder import provenance could not be confirmed for document %s (%s)",
            metadata.get("document_id", "unknown"), type(exc).__name__,
        )
        raise FolderImportProvenanceError("folder import provenance not confirmed") from exc
    return confirmed


def existing_matching_folder_import(
    store,
    storage,
    relative_path: str,
    source_relative_path: str,
    import_id: str,
    actor: str,
    source_identity: str,
    content: BinaryIO,
    logger,
) -> dict | None:
    """Return existing metadata only when a replay matches the committed file.

    The exact actor-scoped import destination and matching SHA-256 bind this
    replay to the bytes already stored. Both stored and incoming content are
    hashed before the route treats an ambiguous upload as complete.
    """
    try:
        metadata = store.get_document(relative_path)
        if metadata.get("last_path") != relative_path:
            return None
        with SpooledTemporaryFile(max_size=8 * 1024 * 1024, mode="w+b") as stored:
            copied = storage.copy_verified_to(
                LogicalObjectId(str(metadata.get("document_id") or "")), stored,
            )
            if not copied.ok:
                return None
            stored.seek(0)
            stored_digest, stored_size = _fingerprint(stored)
            if copied.value.size != stored_size:
                return None
    except (OSError, RuntimeError, ValueError, AttributeError):
        return None
    incoming_position = content.tell()
    try:
        content.seek(0)
        incoming_digest, incoming_size = _fingerprint(content)
    finally:
        content.seek(incoming_position)
    if (
        (incoming_digest, incoming_size) != (stored_digest, stored_size)
        or metadata.get("sha256") != stored_digest
        or ("size" in metadata and metadata["size"] != stored_size)
    ):
        return None
    source_origin = folder_import_origin(import_id, source_relative_path, actor, source_identity)
    if source_origin and not _compatible_origin(_origin(metadata), source_origin):
        return None
    confirmed = persist_folder_import_origin(store, metadata, source_origin, actor, logger)
    # V1 document metadata has no size field; the verified StoragePort copy does.
    return {**confirmed, "size": stored_size}


def folder_import_origin(
    import_id: str, relative_path: str, actor: str = "", source_identity: str = "",
) -> dict:
    """Build stable provenance metadata for a validated source-relative path."""
    path = PurePosixPath(relative_path)
    source = path.parent
    source_path = "" if source.as_posix() == "." else source.as_posix()
    result = {
        "import_id": import_id,
        "folder_id": uuid5(UUID(hex=import_id), source_path).hex if source_path else "",
        "source_path": source_path,
        "source_name": source.name,
        "source_file_path": path.as_posix(),
        "source_file_name": path.name,
    }
    if source_identity:
        from .folder_import_validation import stable_source_folder_id

        result["source_identity"] = source_identity
        if source_path:
            result["folder_id"] = stable_source_folder_id(actor, source_identity, source_path)
    return result


def _fingerprint(stream: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size

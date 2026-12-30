"""Safe idempotency checks for replayed folder-import files."""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath
from tempfile import SpooledTemporaryFile
from typing import BinaryIO
from uuid import UUID, uuid5

from .folder_import_batch_settings import FolderBatchSettings
from .folder_import_validation import parse_imported_at, valid_source_modified_ms
from .v2.contracts import LogicalObjectId


class FolderImportProvenanceError(OSError):
    """The file may exist, but its required provenance is not confirmed."""


class FolderImportMetadataConflict(FolderImportProvenanceError):
    """An incomplete import has not retained its originally selected metadata."""


def _check_unconfirmed_batch_metadata(metadata: dict, settings: FolderBatchSettings | None) -> None:
    """Never acknowledge missing defaults or reapply them over possible user edits.

    Only incomplete origins require this check. Once the origin is persisted,
    a replay must preserve subsequent deliberate metadata edits as before.
    """
    if settings is None or _origin(metadata) is not None:
        return
    tags = {tag.strip() for tag in settings.tags if tag.strip()}
    observed_tags = metadata.get("tags", [])
    if tags and (
        not isinstance(observed_tags, list)
        or not all(isinstance(tag, str) for tag in observed_tags)
        or not tags.issubset(observed_tags)
    ):
        raise FolderImportMetadataConflict("unconfirmed folder import tags")
    if settings.state != "new" and metadata.get("state") != settings.state.strip():
        raise FolderImportMetadataConflict("unconfirmed folder import state")


def _origin(metadata: dict):
    attributes = metadata.get("attributes", {})
    if not isinstance(attributes, dict):
        raise FolderImportProvenanceError("invalid folder import attributes")
    return attributes.get("folder_import_origin")


def _compatible_origin(origin, expected: dict) -> bool:
    return origin is None or (
        isinstance(origin, dict)
        and all(origin.get(key) == expected[key] for key in ("import_id", "source_path"))
        and origin.get("source_identity", "") == expected.get("source_identity", "")
        and all(key not in origin or origin[key] == expected[key]
                for key in ("folder_id", "source_name", "source_file_path", "source_file_name"))
        and valid_source_modified_ms(origin.get("source_modified_ms"))
        and (origin.get("source_modified_ms") is None or "source_modified_ms" not in expected
             or origin["source_modified_ms"] == expected["source_modified_ms"])
    )


def _verified_origin(origin, expected: dict) -> bool:
    return (
        isinstance(origin, dict) and _compatible_origin(origin, expected)
        and all(origin.get(key) == value for key, value in expected.items())
    )


def _origin_snapshot(origin: dict) -> str:
    """Compare persisted JSON values without bool/int or null/absent coercion."""
    return json.dumps(origin, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _import_time(metadata: dict, origin: dict | None) -> str | None:
    """Use the original indexed import time, never the retry time."""
    value = origin.get("imported_at") if origin and "imported_at" in origin else metadata.get("first_seen_at")
    return value if parse_imported_at(value) is not None else None


def _same_byte_count(value: object, expected: object) -> bool:
    """Reject bools and floats even when Python considers them equal to an int."""
    return type(value) is int and type(expected) is int and 0 <= value == expected


def _catalog_size_matches(metadata: dict, expected: int) -> bool:
    return "size" not in metadata or _same_byte_count(metadata["size"], expected)


def _same_document_content(before: dict, after: object) -> bool:
    """Keep the confirmed origin bound to the same catalog content and location."""
    return (
        isinstance(after, dict)
        and all(after.get(key) == before.get(key) for key in ("document_id", "last_path", "sha256"))
        and ("size" not in before or _same_byte_count(after.get("size"), before["size"]))
    )


def _check_replay_snapshot(before: dict, after: dict, size: int) -> None:
    if not _same_document_content(before, after) or not _catalog_size_matches(after, size):
        raise FolderImportProvenanceError("folder import document changed during verification")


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
    merged_origin = {**(origin or {}), **expected}
    try:
        # Capture the requested values before handing the nested object to the writer.
        required_keys = tuple(merged_origin)
        snapshot = _origin_snapshot(merged_origin)
        store.update_metadata(
            metadata["document_id"],
            attributes={"folder_import_origin": merged_origin},
            author=actor,
        )
        confirmed = store.get_document(metadata["document_id"])
        if not _same_document_content(metadata, confirmed):
            raise ValueError("unconfirmed folder import document")
        observed = _origin(confirmed)
        if (
            not isinstance(observed, dict)
            or not _compatible_origin(observed, expected)
            or any(key not in observed for key in required_keys)
            or _origin_snapshot({key: observed[key] for key in required_keys}) != snapshot
        ):
            raise ValueError("unconfirmed folder import provenance")
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning(
            "Folder import provenance could not be confirmed for document %s (%s)",
            metadata.get("document_id", "unknown"), type(exc).__name__,
        )
        raise FolderImportProvenanceError("folder import provenance not confirmed") from exc
    return confirmed


def _check_new_import_snapshot(metadata: dict, stored, destination: str) -> None:
    """The web storage adapters expose the content SHA-256 as version."""
    if (
        not isinstance(metadata, dict)
        or not isinstance(stored.version, str)
        or len(stored.version) != 64
        or any(char not in "0123456789abcdef" for char in stored.version)
        or type(stored.size) is not int or stored.size < 0
        or stored.location.relative_path != destination
        or metadata.get("document_id") != stored.object_id.value
        or metadata.get("last_path") != destination
        or metadata.get("sha256") != stored.version
        or not _catalog_size_matches(metadata, stored.size)
    ):
        raise FolderImportProvenanceError("new folder import does not match storage result")


def confirm_new_folder_import(store, metadata: dict, stored, destination: str,
                              expected: dict, actor: str, logger, *,
                              batch_settings: FolderBatchSettings | None = None) -> dict:
    """Bind first-time provenance to the exact successful storage result."""
    _check_new_import_snapshot(metadata, stored, destination)
    _check_unconfirmed_batch_metadata(metadata, batch_settings)
    confirmed = persist_folder_import_origin(store, metadata, expected, actor, logger)
    _check_new_import_snapshot(confirmed, stored, destination)
    return confirmed


class _FolderDigestSink:
    """Stream a verified copy to a digest without a second full temporary file."""
    def __init__(self, total):
        self.sha = hashlib.sha256()
        self.size = 0
        self.total = total

    def write(self, block):
        self.size += len(block)
        if self.size > self.total:
            raise OSError("folder receipt length mismatch")
        self.sha.update(block)
        return len(block)


def verify_existing_folder_receipt(store, storage, relative_path, expected, sha256, total):
    """Validate already-confirmed origin and exact content without a metadata write.

    Unlike legacy replay repair, a new staged ID must not claim an unrelated
    same-byte destination whose original provenance has never been confirmed.
    """
    try:
        metadata = store.get_document(relative_path)
        origin = _origin(metadata)
        if (metadata.get("last_path") != relative_path or metadata.get("sha256") != sha256
                or metadata.get("deleted_at") or metadata.get("system_state") == "webdav_deleted"
                or not _catalog_size_matches(metadata,total) or not _verified_origin(origin,expected)):
            return None
        imported_at = _import_time(metadata,origin)
        if imported_at is not None and origin.get("imported_at") != imported_at:
            return None
        sink = _FolderDigestSink(total)
        copied = storage.copy_verified_to(LogicalObjectId(metadata["document_id"]),sink)
        if (not copied.ok or copied.value.object_id.value != metadata["document_id"]
                or copied.value.location.relative_path != relative_path or copied.value.version != sha256
                or not _same_byte_count(copied.value.size,total) or sink.size != total
                or sink.sha.hexdigest() != sha256):
            return None
        current = store.get_document(metadata["document_id"])
        _check_replay_snapshot(metadata,current,total)
        if (current.get("deleted_at") or current.get("system_state") == "webdav_deleted"
                or _origin_snapshot(_origin(current)) != _origin_snapshot(origin)):
            return None
        return {**current,"size":total}
    except (OSError, RuntimeError, TypeError, ValueError, AttributeError, KeyError):
        return None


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
    *,
    source_modified_ms: int | None = None,
    batch_settings: FolderBatchSettings | None = None,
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
            # The verified copy must describe the same logical object, bytes
            # and location as the catalog snapshot, not merely the same length.
            if (
                not _same_byte_count(copied.value.size, stored_size)
                or copied.value.object_id.value != metadata.get("document_id")
                or copied.value.version != stored_digest
                or copied.value.location.relative_path != relative_path
            ):
                return None
    except (OSError, RuntimeError, ValueError, AttributeError):
        return None
    try:
        incoming_position = content.tell()
        try:
            content.seek(0)
            incoming_digest, incoming_size = _fingerprint(content)
        finally:
            content.seek(incoming_position)
    except (OSError, ValueError) as exc:
        logger.warning("Folder import replay stream could not be verified (%s)", type(exc).__name__)
        raise FolderImportProvenanceError("folder import replay stream not verified") from exc
    if (
        (incoming_digest, incoming_size) != (stored_digest, stored_size)
        or metadata.get("sha256") != stored_digest
        or not _catalog_size_matches(metadata, stored_size)
    ):
        return None
    source_origin = folder_import_origin(
        import_id, source_relative_path, actor, source_identity, source_modified_ms=source_modified_ms,
    )
    if source_origin and not _compatible_origin(_origin(metadata), source_origin):
        return None
    # The catalog may have changed while copying or hashing the upload. Do not
    # write provenance or acknowledge a replay using the earlier snapshot.
    try:
        current = store.get_document(metadata["document_id"])
    except (OSError, RuntimeError, ValueError) as exc:
        raise FolderImportProvenanceError("folder import document could not be rechecked") from exc
    _check_replay_snapshot(metadata, current, stored_size)
    _check_unconfirmed_batch_metadata(current, batch_settings)
    confirmed = persist_folder_import_origin(store, current, source_origin, actor, logger)
    _check_replay_snapshot(current, confirmed, stored_size)
    # V1 document metadata has no size field; the verified StoragePort copy does.
    return {**confirmed, "size": stored_size}


def folder_import_origin(
    import_id: str, relative_path: str, actor: str = "", source_identity: str = "",
    *, source_modified_ms: int | None = None,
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
    if not valid_source_modified_ms(source_modified_ms):
        raise ValueError("invalid source modification time")
    if source_modified_ms is not None:
        result["source_modified_ms"] = source_modified_ms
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

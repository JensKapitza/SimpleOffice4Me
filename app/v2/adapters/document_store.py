"""V2 StoragePort adapter over the existing V1 DocumentStore.

This adapter is deliberately transitional: it preserves all existing V1 files,
metadata, version archives, audit hooks and recovery behavior while presenting
the V2 logical-object contract to new application services.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import BinaryIO, Callable

from app.document_store import DocumentStore
from app.safe_paths import resolve_file_under, resolve_under

from ..contracts import (
    ErrorCode,
    LogicalObjectId,
    OperationResult,
    StorageLocation,
    StoredObject,
)


class DocumentStoreStorageAdapter:
    def __init__(self, root: str | Path, actor: str):
        self.store = DocumentStore(root)
        self.actor = str(actor or "").strip()
        if not self.actor:
            raise ValueError("storage adapter requires an actor")

    @staticmethod
    def _stored(metadata: dict) -> StoredObject:
        return StoredObject(
            object_id=LogicalObjectId(str(metadata["document_id"])),
            version=str(metadata.get("sha256") or metadata.get("content_sha256") or ""),
            size=int(metadata.get("size") or 0),
            location=StorageLocation(str(metadata.get("last_path") or "")),
        )

    @staticmethod
    def _failure(exc: Exception):
        message = str(exc)
        lowered = message.casefold()
        if isinstance(exc, FileExistsError):
            code = ErrorCode.CONFLICT
        elif isinstance(exc, PermissionError):
            code = ErrorCode.FORBIDDEN
        elif isinstance(exc, FileNotFoundError) or "unknown document" in lowered or "unavailable" in lowered:
            code = ErrorCode.NOT_FOUND
        elif isinstance(exc, RuntimeError) and ("verified" in lowered or "integrity" in lowered):
            code = ErrorCode.INTEGRITY_ERROR
        elif "changed since" in lowered or "already exists" in lowered:
            code = ErrorCode.CONFLICT
        elif isinstance(exc, OSError):
            code = ErrorCode.STORAGE_UNAVAILABLE
        else:
            code = ErrorCode.INVALID_INPUT
        return OperationResult.failure(
            code,
            message,
            retryable=code in {ErrorCode.STORAGE_UNAVAILABLE, ErrorCode.RETRYABLE},
        )

    def stat(self, object_id: LogicalObjectId) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.get_document(object_id.value)
            if metadata.get("system_state") == "webdav_deleted" or metadata.get("deleted_at"):
                return OperationResult.failure(ErrorCode.NOT_FOUND, "document is deleted")
            path = resolve_file_under(self.store.root, str(metadata.get("last_path") or ""))
            return OperationResult.success(self._stored({**metadata, "size": path.stat().st_size}))
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            return self._failure(exc)

    def read_bytes(self, object_id: LogicalObjectId) -> OperationResult[bytes]:
        try:
            metadata = self.store.get_document(object_id.value)
            if metadata.get("system_state") == "webdav_deleted" or metadata.get("deleted_at"):
                return OperationResult.failure(
                    ErrorCode.NOT_FOUND,
                    "document is deleted",
                )
            path = resolve_file_under(self.store.root, str(metadata.get("last_path") or ""))
            content = path.read_bytes()
            expected = str(metadata.get("sha256") or "")
            if expected and hashlib.sha256(content).hexdigest() != expected:
                return OperationResult.failure(
                    ErrorCode.INTEGRITY_ERROR,
                    "document content does not match stored integrity metadata",
                )
            return OperationResult.success(content)
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def copy_verified_to(
        self,
        object_id: LogicalObjectId,
        target: BinaryIO,
    ) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.get_document(object_id.value)
            if metadata.get("system_state") == "webdav_deleted" or metadata.get("deleted_at"):
                return OperationResult.failure(
                    ErrorCode.NOT_FOUND,
                    "document is deleted",
                )
            path = resolve_file_under(
                self.store.root,
                str(metadata.get("last_path") or ""),
            )
            expected = str(metadata.get("sha256") or "")
            digest = hashlib.sha256()
            total = 0
            with path.open("rb") as source:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    written = target.write(block)
                    if written is not None and int(written) != len(block):
                        raise OSError("storage target accepted a partial write")
                    digest.update(block)
                    total += len(block)
            actual = digest.hexdigest()
            if expected and actual != expected:
                return OperationResult.failure(
                    ErrorCode.INTEGRITY_ERROR,
                    "document content does not match stored integrity metadata",
                )
            return OperationResult.success(
                StoredObject(
                    object_id=object_id,
                    version=expected or actual,
                    size=total,
                    location=StorageLocation(str(metadata.get("last_path") or "")),
                )
            )
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            return self._failure(exc)

    def copy_verified_range_to(
        self,
        object_id: LogicalObjectId,
        target: BinaryIO,
        *,
        start: int,
        length: int | None = None,
    ) -> OperationResult[StoredObject]:
        try:
            if isinstance(start, bool) or not isinstance(start, int) or start < 0:
                raise ValueError("verified range start must be a non-negative integer")
            if length is not None and (
                isinstance(length, bool) or not isinstance(length, int) or length < 0
            ):
                raise ValueError("verified range length must be a non-negative integer")
            end = None if length is None else start + length
            metadata = self.store.get_document(object_id.value)
            if metadata.get("system_state") == "webdav_deleted" or metadata.get("deleted_at"):
                return OperationResult.failure(
                    ErrorCode.NOT_FOUND,
                    "document is deleted",
                )
            path = resolve_file_under(
                self.store.root,
                str(metadata.get("last_path") or ""),
            )
            expected = str(metadata.get("sha256") or "")
            digest = hashlib.sha256()
            total = 0
            with path.open("rb") as source:
                while True:
                    block = source.read(1024 * 1024)
                    if not block:
                        break
                    block_start = total
                    block_end = total + len(block)
                    selected_start = max(start, block_start)
                    selected_end = block_end if end is None else min(end, block_end)
                    if selected_start < selected_end:
                        fragment = block[
                            selected_start - block_start:selected_end - block_start
                        ]
                        written = target.write(fragment)
                        if written is not None and int(written) != len(fragment):
                            raise OSError("storage target accepted a partial write")
                    digest.update(block)
                    total = block_end
            if start > total:
                raise ValueError("verified range starts beyond the end of the object")
            actual = digest.hexdigest()
            if expected and actual != expected:
                return OperationResult.failure(
                    ErrorCode.INTEGRITY_ERROR,
                    "document content does not match stored integrity metadata",
                )
            return OperationResult.success(
                StoredObject(
                    object_id=object_id,
                    version=expected or actual,
                    size=total,
                    location=StorageLocation(str(metadata.get("last_path") or "")),
                )
            )
        except (OSError, RuntimeError, ValueError, TypeError) as exc:
            return self._failure(exc)

    def create_bytes(self, location: StorageLocation, content: bytes) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.create_document_at(
                location.relative_path,
                bytes(content),
                self.actor,
            )
            return OperationResult.success(self._stored(metadata))
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def import_stream(
        self,
        stream,
        filename: str,
        *,
        archive: bool = False,
        max_bytes: int = 512 * 1024 * 1024,
    ) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.import_upload(
                stream,
                filename,
                self.actor,
                archive=bool(archive),
                max_bytes=int(max_bytes),
            )
            stored = self._stored(metadata)
            if stored.size == 0:
                path = resolve_file_under(self.store.root, str(metadata.get("last_path") or ""))
                stored = StoredObject(
                    object_id=stored.object_id,
                    version=stored.version,
                    size=path.stat().st_size,
                    location=stored.location,
                )
            return OperationResult.success(stored)
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def import_stream_at(
        self, location: StorageLocation, stream: BinaryIO, *,
        max_bytes: int = 512 * 1024 * 1024,
        private_staging_directory: Path | None = None,
        private_staging_id: str = "",
        expected_sha256: str = "",
        private_publish_check: Callable[[], None] | None = None,
    ) -> OperationResult[StoredObject]:
        try:
            # Folder imports can be the first document operation in a fresh install.
            self.store.root.mkdir(parents=True, exist_ok=True)
            target = resolve_under(self.store.root, location.relative_path, strict=False)
            target.parent.mkdir(parents=True, exist_ok=True)
            self.store.ensure_folder_policy(target.parent, self.actor)
            metadata = self.store.create_document_stream_at(
                location.relative_path, stream, self.actor, max_bytes=int(max_bytes),
                **({
                    "private_staging_directory": private_staging_directory,
                    "private_staging_id": private_staging_id,
                    "expected_sha256": expected_sha256,
                    "private_publish_check": private_publish_check,
                } if private_staging_directory is not None or private_staging_id or expected_sha256 or private_publish_check is not None else {}),
            )
            stored = self._stored(metadata)
            if stored.size == 0:
                path = resolve_file_under(self.store.root, stored.location.relative_path)
                stored = StoredObject(
                    object_id=stored.object_id,
                    version=stored.version,
                    size=path.stat().st_size,
                    location=stored.location,
                )
            return OperationResult.success(stored)
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def replace_bytes(
        self,
        object_id: LogicalObjectId,
        content: bytes,
        *,
        expected_version: str | None = None,
        source: str = "v2-storage-adapter",
        restored_from_version: str = "",
    ) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.replace_content(
                object_id.value,
                bytes(content),
                self.actor,
                expected_sha256=str(expected_version or ""),
                source=str(source or "v2-storage-adapter"),
                restored_from_sha256=str(restored_from_version or ""),
            )
            return OperationResult.success(self._stored(metadata))
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def copy(
        self,
        object_id: LogicalObjectId,
        destination: StorageLocation,
    ) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.copy_document(
                object_id.value,
                destination.relative_path,
                self.actor,
            )
            stored = self._stored(metadata)
            if stored.object_id == object_id:
                return OperationResult.failure(
                    ErrorCode.INTEGRITY_ERROR,
                    "copied document reused the source identity",
                )
            return OperationResult.success(stored)
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def copy_replace(
        self,
        source_id: LogicalObjectId,
        destination_id: LogicalObjectId,
        *,
        expected_source_version: str,
        expected_destination_version: str,
        max_bytes: int = 512 * 1024 * 1024,
    ) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.replace_document_via_copy(
                source_id.value,
                destination_id.value,
                self.actor,
                expected_source_sha256=str(expected_source_version or ""),
                expected_destination_sha256=str(expected_destination_version or ""),
                max_bytes=int(max_bytes),
            )
            return OperationResult.success(self._stored(metadata))
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def move_replace(
        self,
        source_id: LogicalObjectId,
        destination_id: LogicalObjectId,
        *,
        expected_source_version: str,
        expected_destination_version: str,
        max_bytes: int = 512 * 1024 * 1024,
    ) -> OperationResult[StoredObject]:
        try:
            result = self.store.replace_document_via_move(
                source_id.value,
                destination_id.value,
                self.actor,
                expected_source_sha256=str(expected_source_version or ""),
                expected_destination_sha256=str(expected_destination_version or ""),
                max_bytes=int(max_bytes),
            )
            return OperationResult.success(self._stored(result["document"]))
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def delete(
        self,
        object_id: LogicalObjectId,
        *,
        expected_version: str | None = None,
    ) -> OperationResult[str]:
        try:
            metadata = self.store.get_document(object_id.value)
            version = str(metadata.get("sha256") or "")
            self.store.soft_delete_document(
                object_id.value,
                self.actor,
                expected_sha256=str(expected_version or ""),
            )
            return OperationResult.success(version)
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def restore(
        self,
        object_id: LogicalObjectId,
        destination: StorageLocation,
        *,
        expected_version: str | None = None,
    ) -> OperationResult[StoredObject]:
        try:
            metadata = self.store.restore_soft_deleted(
                object_id.value,
                destination.relative_path,
                str(expected_version or ""),
                self.actor,
            )
            return OperationResult.success(self._stored(metadata))
        except (OSError, PermissionError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

    def move(
        self,
        object_id: LogicalObjectId,
        destination: StorageLocation,
    ) -> OperationResult[StoredObject]:
        try:
            target = Path(destination.relative_path)
            metadata = self.store.move_document(
                object_id.value,
                target.parent.as_posix(),
                self.actor,
                destination_name=target.name,
            )
            stored = self._stored(metadata)
            if stored.object_id != object_id:
                return OperationResult.failure(
                    ErrorCode.INTEGRITY_ERROR,
                    "document identity changed during move",
                )
            return OperationResult.success(stored)
        except (OSError, RuntimeError, ValueError) as exc:
            return self._failure(exc)

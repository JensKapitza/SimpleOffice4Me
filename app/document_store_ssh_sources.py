"""Persistent SSH-source settings and explicit imports into DocumentStore."""
from __future__ import annotations

import re
import shlex
import shutil
import subprocess
import uuid
import hashlib
import io
from pathlib import Path
from typing import Any

from .document_store_core import atomic_json_write, utc_now
from .file_lock import exclusive_file_lock


class _DocumentStoreSshSources:
    def ssh_sources(self) -> list[dict[str, Any]]:
        self.initialize()
        return self._read_json(self.ssh_sources_path, {"sources": []}).get("sources", [])

    def register_ssh_source(self, name: str, host: str, username: str, remote_path: str, key_path: str, actor: str, *, sftp_options=None) -> dict[str, Any]:
        self._require_actor(actor)
        values = {"name": name.strip(), "host": host.strip(), "username": username.strip(), "remote_path": remote_path.strip(), "key_path": key_path.strip()}
        if not all(values[key] for key in ("name", "host", "username", "remote_path")):
            raise ValueError("name, host, SSH user and remote path are required")
        if any("\n" in value or "\x00" in value for value in values.values()):
            raise ValueError("SSH source values must not contain control characters")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", values["host"]) or not re.fullmatch(r"[A-Za-z0-9_.-]+", values["username"]):
            raise ValueError("SSH host or user contains unsupported characters")
        if not values["remote_path"].startswith("/"):
            raise ValueError("remote SSH path must be absolute")
        options = {}
        if sftp_options is not None:
            from .android_sftp_import import source_options
            options = source_options(sftp_options.get("port"), sftp_options.get("host_fingerprint", ""))
        record = {"source_id": str(uuid.uuid4()), **values, **options, "created_by": actor, "created_at": utc_now(), "last_sync_at": None}
        with exclusive_file_lock(self.ssh_sources_path.with_suffix(".lock")):
            payload = self._read_json(self.ssh_sources_path, {"sources": []})
            payload["sources"] = [*payload.get("sources", []), record]
            atomic_json_write(self.ssh_sources_path, payload)
        self._event("ssh_source_registered", {"source_id": record["source_id"], "actor": actor, "host": values["host"]})
        self._record_revision("ssh_source_registered", actor, "ssh-sources", record["source_id"], record)
        return record

    def configure_android_ssh_source(self, source_id: str, port, host_fingerprint: str, actor: str) -> None:
        """Attach verified Android settings once without changing the existing source."""
        from .android_sftp_import import source_options
        self._require_actor(actor)
        options = source_options(port, host_fingerprint)
        with exclusive_file_lock(self.ssh_sources_path.with_suffix(".lock")):
            payload = self._read_json(self.ssh_sources_path, {"sources": []})
            source = next((row for row in payload.get("sources", []) if row.get("source_id") == source_id), None)
            if source is None:
                raise ValueError("Diese SSH-Quelle ist nicht mehr vorhanden.")
            if source.get("host_fingerprint"):
                if source.get("port") == options["port"] and source["host_fingerprint"] == options["host_fingerprint"]:
                    return
                raise ValueError("Der Fingerabdruck dieser Quelle ist bereits hinterlegt und wurde nicht geändert.")
            source.update(options)
            atomic_json_write(self.ssh_sources_path, payload)
        self._event("android_ssh_source_configured", {"source_id": source_id, "actor": actor})
        self._record_revision("android_ssh_source_configured", actor, "ssh-sources", source_id, source)

    def sync_ssh_source(self, source_id: str, actor: str, *, android_instance=None) -> int:
        self._require_actor(actor)
        source = next((item for item in self.ssh_sources() if item.get("source_id") == source_id), None)
        if source is None:
            raise ValueError("unknown SSH source")
        if android_instance:
            from tempfile import TemporaryDirectory
            from .android_sftp_import import IMPORT_LOCK, download_source
            if not source.get("host_fingerprint"):
                raise ValueError("Für diese Quelle unter SSH-Systeme zuerst Android-SFTP einrichten.")
            if not IMPORT_LOCK.acquire(blocking=False):
                raise RuntimeError("Ein Android-SFTP-Import läuft bereits.")
            try:
                self.control.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(prefix="sftp-import-", dir=self.control) as temp:
                    staging = Path(temp)
                    download_source(source, staging, android_instance)
                    result = self._import_android_ssh_directory(
                        staging, f"SSH-{source['name']}-{source_id[:8]}", actor,
                    )
                    if result["errors"]:
                        raise RuntimeError(f"SFTP-Import unvollständig: {result['copied']} übernommen, {result['errors']} fehlgeschlagen.")
                    imported = int(result["copied"])
            finally:
                IMPORT_LOCK.release()
        else:
            imported = self._sync_rsync_source(source, actor)
        with exclusive_file_lock(self.ssh_sources_path.with_suffix(".lock")):
            payload = self._read_json(self.ssh_sources_path, {"sources": []})
            synced = next((row for row in payload.get("sources", []) if row.get("source_id") == source_id), None)
            if synced is not None:
                synced.update(last_sync_at=utc_now(), last_sync_by=actor)
                atomic_json_write(self.ssh_sources_path, payload)
        self._event("ssh_source_synced", {"source_id": source_id, "actor": actor, "imported": imported})
        if synced is not None:
            self._record_revision("ssh_source_synced", actor, "ssh-sources", source_id, synced)
        return imported

    def _import_android_ssh_directory(self, source_root: Path, label: str, actor: str):
        """Import Android SFTP files through the active document StoragePort."""
        from .android_sftp_import import MAX_BYTES
        from .virtual_filesystem import VirtualFileSystem

        supplied_root = Path(source_root)
        if supplied_root.is_symlink() or not supplied_root.is_dir():
            raise ValueError("source directory must be a regular directory")
        root = supplied_root.resolve()
        safe_label = re.sub(r"[^A-Za-z0-9._-]+", "-", label.strip()).strip(".-") or "storage"
        vfs = VirtualFileSystem.from_store(self.root)
        destination_root = Path("imports") / safe_label
        copied = unchanged = skipped = errors = 0

        def ensure_directory(relative: Path):
            current = Path()
            for part in relative.parts:
                current /= part
                physical = self.root / current
                self._verify_import_destination(physical)
                if not physical.exists():
                    try:
                        vfs.mkdir(actor, current.as_posix())
                    except FileExistsError:
                        if not physical.is_dir() or physical.is_symlink():
                            raise
                if physical.is_symlink() or not physical.is_dir():
                    raise PermissionError("Android-SFTP-Importziel ist kein regulärer Ordner")

        def existing_digest(path: Path, expected_size: int):
            """Hash an existing VFS object in bounded ranges, never by full read."""
            digest = hashlib.sha256()
            offset = 0
            while offset < expected_size:
                chunk = io.BytesIO()
                length = min(1024 * 1024, expected_size - offset)
                vfs.copy_verified_range_to(
                    actor, path.as_posix(), chunk, start=offset, length=length,
                )
                data = chunk.getvalue()
                if not data:
                    return None
                digest.update(data)
                offset += len(data)
            return digest.hexdigest() if offset == expected_size else None

        for source_path in sorted(root.rglob("*"), key=lambda item: str(item).casefold()):
            try:
                if not source_path.is_file() or source_path.is_symlink():
                    skipped += 1
                    continue
                size = source_path.stat(follow_symlinks=False).st_size
                if size > MAX_BYTES:
                    raise ValueError("Android-SFTP-Datei überschreitet das Größenlimit")
                relative = source_path.relative_to(root)
                target = destination_root / relative
                ensure_directory(target.parent)
                content = source_path.read_bytes()
                digest = hashlib.sha256(content).hexdigest()
                try:
                    existing = vfs.file_entry(actor, target.as_posix())
                except FileNotFoundError:
                    existing = None
                if existing is not None and existing.size == size and existing_digest(target, size) == digest:
                    unchanged += 1
                    continue
                if existing is not None:
                    target = target.with_name(f"{target.stem}-{digest[:12]}{target.suffix}")
                    try:
                        existing = vfs.file_entry(actor, target.as_posix())
                    except FileNotFoundError:
                        existing = None
                    if existing is not None and existing.size == size and existing_digest(target, size) == digest:
                        unchanged += 1
                        continue
                    if existing is not None:
                        raise FileExistsError("hash-suffixed Android-SFTP destination differs")
                metadata = vfs.write_bytes(
                    actor, target.as_posix(), content, create_only=True, max_bytes=MAX_BYTES,
                )
                self._event("file_imported", {
                    "source": "android-sftp", "path": target.as_posix(), "actor": actor,
                })
                self._record_revision("document_imported", actor, "documents", metadata["document_id"], metadata)
                copied += 1
            except (OSError, RuntimeError, ValueError) as exc:
                errors += 1
                self._event("directory_import_file_skipped", {
                    "source": str(source_path), "error": str(exc), "actor": actor,
                })

        result = {
            "source": "android-sftp", "destination": destination_root.as_posix(),
            "copied": copied, "unchanged": unchanged, "skipped": skipped, "errors": errors,
        }
        self._event("directory_imported", {**result, "actor": actor})
        self._record_revision("directory_imported", actor, "documents", safe_label, result)
        return result

    def _sync_rsync_source(self, source, actor):
        source_id = source["source_id"]
        if shutil.which("rsync") is None:
            raise RuntimeError("rsync is required for SSH import; on Windows use WSL or install rsync")
        staging = self.control / "ssh-staging" / source_id
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        remote = f"{source['username']}@{source['host']}:{source['remote_path'].rstrip('/')}/"
        command = ["rsync", "-a", "--no-links", "--safe-links"]
        if source.get("key_path"):
            key_path = Path(source["key_path"]).expanduser()
            if not key_path.is_file():
                raise ValueError("configured SSH key file is unavailable")
            command.extend(["-e", shlex.join(["ssh", "-i", str(key_path)])])
        command.extend(["--", remote, f"{staging}/"])
        result = subprocess.run(command, capture_output=True, text=True, timeout=3600)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "SSH import failed")
        return int(self.import_directory(staging, f"SSH-{source['name']}", actor)["copied"])

    def remove_ssh_source(self, source_id: str, actor: str) -> None:
        self._require_actor(actor)
        with exclusive_file_lock(self.ssh_sources_path.with_suffix(".lock")):
            payload = self._read_json(self.ssh_sources_path, {"sources": []})
            source = next((item for item in payload.get("sources", []) if item.get("source_id") == source_id), None)
            if source is None:
                raise ValueError("unknown SSH source")
            payload["sources"] = [item for item in payload["sources"] if item.get("source_id") != source_id]
            atomic_json_write(self.ssh_sources_path, payload)
        self._event("ssh_source_removed", {"source_id": source_id, "actor": actor, "host": source.get("host", "")})
        self._record_revision("ssh_source_removed", actor, "ssh-sources", source_id, source)

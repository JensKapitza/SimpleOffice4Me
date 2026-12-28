"""Bind portable path identities across resumable multipart folder batches."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .document_store_core import CONTROL_DIR


class FolderBatchPathConflict(ValueError):
    """The selected path or root identity contradicts a reserved batch path."""


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _path_entries(paths: list[str], source_ids: list[str]) -> dict[bytes, tuple[bytes, int, str]]:
    """Use the same slash normalization and Unicode casefold as upload validation."""
    if len(paths) != len(source_ids):
        raise ValueError("unaligned folder import paths")
    entries = {}
    for path, source_id in zip(paths, source_ids):
        parts = path.replace(chr(92), "/").split("/")
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            key = _digest(prefix.casefold())
            entry = (_digest(prefix), int(depth == len(parts)), source_id if depth == 1 else "")
            if entries.setdefault(key, entry) != entry:
                raise FolderBatchPathConflict("inconsistent folder batch path")
    return entries


def reserve_folder_batch_paths(root: str | Path, actor_import_id: str,
                               paths: list[str], source_ids: list[str]) -> None:
    """Reserve validated paths before writes; exact replays keep their reservation.

    This is private import control state, not evidence that content was stored.
    Earlier batches from versions without this registry cannot be reconstructed here.
    """
    if not re.fullmatch(r"[a-f0-9]{32}", actor_import_id):
        raise ValueError("invalid actor import identity")
    entries = _path_entries(paths, source_ids)
    directory = Path(root) / CONTROL_DIR / "folder-import-batch-settings"
    directory.mkdir(parents=True, exist_ok=True)
    database = directory / f"{actor_import_id}.paths.sqlite3"
    try:
        with closing(sqlite3.connect(database, timeout=5)) as db, db:
            # A conflicting request must leave no reservations from its other files.
            # Serialize concurrent batches of this import, not independent imports.
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS reserved_path (
                path_key BLOB PRIMARY KEY NOT NULL, spelling BLOB NOT NULL,
                is_file INTEGER NOT NULL, root_identity TEXT NOT NULL
            ) WITHOUT ROWID""")
            for key, entry in entries.items():
                db.execute("""INSERT INTO reserved_path VALUES (?, ?, ?, ?)
                    ON CONFLICT(path_key) DO NOTHING""", (key, *entry))
                saved = db.execute("""SELECT spelling, is_file, root_identity
                    FROM reserved_path WHERE path_key = ?""", (key,)).fetchone()
                if saved != entry:
                    raise FolderBatchPathConflict("inconsistent folder batch path")
    except sqlite3.Error as exc:
        raise OSError("folder batch path registry unavailable") from exc


def check_folder_batch_paths(root: str | Path, actor_import_id: str,
                             paths: list[str], source_ids: list[str]) -> None:
    """Read-only validation of the original path reservations on staged resume."""
    if not re.fullmatch(r"[a-f0-9]{32}",actor_import_id):
        raise ValueError("invalid actor import identity")
    entries = _path_entries(paths,source_ids)
    directory = Path(root) / CONTROL_DIR / "folder-import-batch-settings"
    database = directory / f"{actor_import_id}.paths.sqlite3"
    if directory.is_symlink() or database.is_symlink() or not database.is_file():
        raise FolderBatchPathConflict("missing path reservation")
    try:
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as db:
            for key, entry in entries.items():
                saved = db.execute("SELECT spelling,is_file,root_identity FROM reserved_path WHERE path_key=?",(key,)).fetchone()
                if saved != entry:
                    raise FolderBatchPathConflict("inconsistent folder batch path")
    except sqlite3.Error as exc:
        raise OSError("folder batch path registry unavailable") from exc

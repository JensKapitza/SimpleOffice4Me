"""Remember effective metadata throughout a resumable upload, not in the browser."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .document_store_core import CONTROL_DIR, atomic_json_write
from .file_lock import exclusive_file_lock


MAX_BATCH_SETTINGS_BYTES = 1024 * 1024


@dataclass(frozen=True)
class FolderBatchSettings:
    tags: tuple[str, ...]
    state: str


def _unique_keys(pairs):
    """Reject conflicting persisted settings instead of choosing the last value."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate folder batch setting")
        result[key] = value
    return result


def _validate_settings(saved: object) -> FolderBatchSettings:
    if not isinstance(saved, dict) or type(saved.get("version")) is not int or saved["version"] != 1:
        raise ValueError("unrecognized folder batch settings")
    tags, state = saved.get("tags"), saved.get("state")
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags) or not isinstance(state, str):
        raise ValueError("invalid folder batch settings")
    # Escaped lone surrogates are valid JSON parser output but cannot be
    # written as UTF-8 by the document metadata store.
    for value in (*tags, state):
        value.encode("utf-8")
    return FolderBatchSettings(tuple(tags), state)


def _read_settings(path: Path) -> FolderBatchSettings:
    with path.open("rb") as handle:
        raw = handle.read(MAX_BATCH_SETTINGS_BYTES + 1)
    if len(raw) > MAX_BATCH_SETTINGS_BYTES:
        raise ValueError("folder batch settings exceed size limit")
    try:
        saved = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    except RecursionError as exc:
        raise ValueError("folder batch settings nesting exceeds limit") from exc
    return _validate_settings(saved)


def read_folder_batch_settings(root: str | Path, actor_import_id: str) -> FolderBatchSettings:
    """Existing immutable batch snapshot; never create or replace on resume."""
    if not re.fullmatch(r"[a-f0-9]{32}", actor_import_id):
        raise ValueError("invalid actor import identity")
    directory = Path(root) / CONTROL_DIR / "folder-import-batch-settings"
    path = directory / f"{actor_import_id}.json"
    if directory.is_symlink() or path.is_symlink():
        raise ValueError("unsafe folder batch snapshot")
    return _read_settings(path)


def bind_folder_batch_settings(
    root: str | Path, actor_import_id: str, selected: FolderBatchSettings,
) -> FolderBatchSettings:
    """Bind the first valid batch; callers must pass the server-derived actor import ID."""
    if not re.fullmatch(r"[a-f0-9]{32}", actor_import_id):
        raise ValueError("invalid actor import identity")
    directory = Path(root) / CONTROL_DIR / "folder-import-batch-settings"
    path = directory / f"{actor_import_id}.json"
    # The lock also protects atomic_json_write's fixed temporary file name.
    with exclusive_file_lock(directory / ".lock"):
        try:
            return _read_settings(path)
        except FileNotFoundError:
            payload = {"version": 1, "tags": list(selected.tags), "state": selected.state}
            validated = _validate_settings(payload)
            # Match atomic_json_write, including platform newline translation,
            # so a newly written snapshot can always be read under our limit.
            encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").replace("\n", os.linesep)
            if len(encoded.encode("utf-8")) > MAX_BATCH_SETTINGS_BYTES:
                raise ValueError("folder batch settings exceed size limit")
            atomic_json_write(path, payload)
            return validated

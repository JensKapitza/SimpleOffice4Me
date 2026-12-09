"""Remember effective metadata throughout a resumable upload, not in the browser."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .document_store_core import CONTROL_DIR, atomic_json_write
from .file_lock import exclusive_file_lock


@dataclass(frozen=True)
class FolderBatchSettings:
    tags: tuple[str, ...]
    state: str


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
            with path.open(encoding="utf-8") as handle:
                saved = json.load(handle)
        except FileNotFoundError:
            atomic_json_write(path, {"version": 1, "tags": list(selected.tags), "state": selected.state})
            return selected
        if not isinstance(saved, dict) or saved.get("version") != 1:
            raise ValueError("unrecognized folder batch settings")
        tags, state = saved.get("tags"), saved.get("state")
        if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags) or not isinstance(state, str):
            raise ValueError("invalid folder batch settings")
        return FolderBatchSettings(tuple(tags), state)

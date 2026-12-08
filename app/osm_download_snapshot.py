"""Read and replace the version metadata for one partial OSM download."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable


def load_snapshot_identity(
    path: Path, validate: Callable[[object, object], tuple[str, str] | None],
) -> tuple[str, str] | None:
    try:
        with path.open(encoding="utf-8") as fp:
            value = json.loads(fp.read(4096))
        if isinstance(value, dict) and value.get("version") == 1:
            return validate(value.get("url"), value.get("etag"))
    except (OSError, ValueError):
        pass
    return None


def save_snapshot_identity(path: Path, identity: tuple[str, str]) -> None:
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps({"version": 1, "url": identity[0], "etag": identity[1]}), encoding="utf-8")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)

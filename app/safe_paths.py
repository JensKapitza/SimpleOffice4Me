"""Central filesystem path validation for untrusted names and relative paths."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

from werkzeug.security import safe_join
from werkzeug.utils import secure_filename


PRIVATE_STAGE_SEGMENT = ".simpleoffice-upload-staging-v1"


def is_private_upload_staging_path(value: str | Path) -> bool:
    """Identify transient upload staging, including resolved external aliases."""
    return PRIVATE_STAGE_SEGMENT in {
        part.casefold().rstrip(" .") for part in str(value or "").replace(chr(92), "/").split("/")
    }


def is_v2_control_path(value: str | Path) -> bool:
    """Identify the reserved top-level V2 namespace in a managed relative path."""
    normalized = Path(str(value or "").replace(chr(92), "/"))
    return bool(normalized.parts and os.path.normcase(normalized.parts[0]) == ".simpleoffice-v2")


def safe_filename(value: str, *, fallback: str = "file", max_length: int = 180) -> str:
    """Return a single safe filename, never a caller-controlled path."""
    raw = str(value or "").replace("\\", "/").split("/")[-1].strip()
    name = secure_filename(raw)
    if not name or name in {".", ".."}:
        name = secure_filename(fallback) or "file"
    return name[:max_length]


def normalize_path(value: str | Path, *, strict: bool = False) -> Path:
    """Return an absolute normalized path, resolving symlinks with realpath.

    This helper is for trusted/configured paths. Untrusted relative input must
    use :func:`resolve_under`, which additionally proves containment in a safe
    root before the result is handed to file I/O.
    """
    raw = os.fspath(Path(value).expanduser())
    normalized = os.path.normpath(raw)
    resolved = Path(os.path.realpath(normalized))
    if strict:
        return resolved.resolve(strict=True)
    return resolved


def _portable_relative(value: str | Path) -> Path:
    """Interpret both POSIX and Windows separators before filesystem access."""
    raw = str(value or "")
    windows_path = PureWindowsPath(raw)
    if "\x00" in raw or Path(raw).is_absolute() or windows_path.is_absolute() or windows_path.drive:
        raise ValueError("absolute or invalid paths are not allowed")
    normalized = os.path.normpath(raw.replace("\\", "/") or ".")
    relative = Path(normalized)
    if relative.is_absolute() or any(part == ".." for part in relative.parts):
        raise ValueError("path traversal is not allowed")
    return relative


def resolve_under(root: str | Path, value: str | Path = ".", *, strict: bool = False) -> Path:
    """Normalize VALUE below ROOT and reject traversal and symlink escapes.

    Werkzeug's ``safe_join`` rejects lexical escapes before a filesystem path is
    formed. ``normpath`` then canonicalizes dot segments and ``realpath`` follows
    existing links. The final ``relative_to`` check proves the physical target
    still remains below the configured root.
    """
    root_path = normalize_path(root, strict=True)
    requested = _portable_relative(value)
    if is_private_upload_staging_path(root_path) or is_private_upload_staging_path(requested):
        raise ValueError("private upload staging is not managed storage")
    joined = safe_join(os.fspath(root_path), requested.as_posix())
    if joined is None:
        raise ValueError("path must remain inside the configured root")
    normalized = os.path.normpath(joined)
    candidate = Path(os.path.realpath(normalized))
    try:
        candidate.relative_to(root_path)
    except ValueError as exc:
        raise ValueError("path must remain inside the configured root") from exc
    if strict:
        candidate = candidate.resolve(strict=True)
        try:
            candidate.relative_to(root_path)
        except ValueError as exc:
            raise ValueError("path must remain inside the configured root") from exc
    if is_private_upload_staging_path(candidate):
        raise ValueError("private upload staging is not managed storage")
    return candidate


def resolve_file_under(root: str | Path, value: str | Path) -> Path:
    """Resolve an existing regular file below ROOT before file I/O."""
    candidate = resolve_under(root, value, strict=True)
    if not candidate.is_file():
        raise ValueError("path must name a regular file inside the configured root")
    return candidate


def open_file_under(root: str | Path, value: str | Path) -> BinaryIO:
    """Open one regular file below ROOT and bind later reads to that file.

    The resolved target and opened descriptor are compared before the caller
    can read content. This detects a symlink or parent-directory swap during
    the path checks; reads after return stay on the checked descriptor even if
    the directory entry changes again.
    """
    root_path = normalize_path(root, strict=True)
    relative = _portable_relative(value)
    if relative == Path("."):
        raise ValueError("path must name a regular file inside the configured root")
    requested = root_path / relative
    candidate = resolve_file_under(root_path, relative)
    if os.path.normcase(os.path.normpath(str(candidate))) != os.path.normcase(
        os.path.normpath(str(requested))
    ):
        raise ValueError("symbolic links are not available for managed files")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(candidate, flags)
    try:
        handle = os.fdopen(descriptor, "rb")
    except OSError:
        os.close(descriptor)
        raise
    try:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode):
            raise ValueError("path must name a regular file inside the configured root")
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root_path)
        if os.path.normcase(os.path.normpath(str(resolved))) != os.path.normcase(
            os.path.normpath(str(candidate))
        ):
            raise ValueError("symbolic links are not available for managed files")
        resolved_stat = resolved.stat()
        if not stat.S_ISREG(resolved_stat.st_mode) or (
            opened.st_dev,
            opened.st_ino,
        ) != (resolved_stat.st_dev, resolved_stat.st_ino):
            raise ValueError("file changed while its path was being checked")
        return handle
    except (OSError, RuntimeError, ValueError):
        handle.close()
        raise


def resolve_directory_under(root: str | Path, value: str | Path = ".") -> Path:
    """Resolve an existing directory below ROOT before directory I/O."""
    candidate = resolve_under(root, value, strict=True)
    if not candidate.is_dir():
        raise ValueError("path must name a directory inside the configured root")
    return candidate


def resolve_for_write_under(root: str | Path, value: str | Path) -> Path:
    """Resolve a possibly-missing destination and prove its nearest existing parent is contained."""
    candidate = resolve_under(root, value, strict=False)
    root_path = normalize_path(root, strict=True)
    if candidate == root_path:
        return candidate
    existing_parent = candidate.parent
    while not existing_parent.exists():
        ancestor = existing_parent.parent
        if ancestor == existing_parent:
            raise ValueError("write path has no existing parent")
        existing_parent = ancestor
    parent = normalize_path(existing_parent, strict=True)
    if not parent.is_dir():
        raise ValueError("write path parent is not a directory")
    try:
        parent.relative_to(root_path)
    except ValueError as exc:
        raise ValueError("write path must remain inside the configured root") from exc
    return candidate


def relative_under(root: str | Path, value: str | Path, *, require_name: bool = False) -> Path:
    """Normalize an untrusted relative path and prove that it remains below ROOT."""
    raw = str(value or "")
    if require_name and raw in {"", "."}:
        raise ValueError("path must remain inside the configured root")
    candidate = resolve_under(root, raw)
    root_path = normalize_path(root, strict=True)
    relative = candidate.relative_to(root_path)
    if require_name and (not relative.parts or relative == Path(".")):
        raise ValueError("path must name a resource inside the configured root")
    return relative


SAFE_DOCUMENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
"""Allowlist for bare document ids (no separators, never ``.``/``..``)."""

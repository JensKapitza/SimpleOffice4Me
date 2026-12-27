"""Verified private-file publication for the legacy document storage adapter."""
from __future__ import annotations

import errno
import hashlib
import hmac
import logging
import os
import re
import stat
from pathlib import Path

from .safe_paths import PRIVATE_STAGE_SEGMENT

_BLOCK = 1024 * 1024
_LOG = logging.getLogger(__name__)


def _private_directory(root: Path, directory: Path, parent: Path):
    actual = directory.resolve(strict=True)
    root = root.resolve(strict=True)
    if (actual != directory or actual.name != PRIVATE_STAGE_SEGMENT
            or actual.is_relative_to(root) or root.is_relative_to(actual)
            or parent.resolve(strict=True) != parent):
        raise ValueError("private publication requires an isolated staging directory")
    info = actual.stat()
    target = parent.stat()
    if (not stat.S_ISDIR(info.st_mode) or not stat.S_ISDIR(target.st_mode)
            or info.st_dev != target.st_dev):
        raise ValueError("private publication requires the destination filesystem")
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise ValueError("private publication requires a service-private directory")
    return info, target


def _identity(info):
    return info.st_dev, info.st_ino


def publish_verified_stream(root, destination, source, total, directory, upload_id, expected_sha256, *, before_publish=None):
    """Keep provisional bytes outside the served tree; never replace a destination."""
    if (not isinstance(upload_id, str) or not re.fullmatch(r"[a-f0-9]{32}", upload_id)
            or not isinstance(expected_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_sha256)):
        raise ValueError("invalid verified publication identity")
    directory = Path(directory)
    source_dir, target_dir = _private_directory(root, directory, destination.parent)
    temporary = directory / (".publish-" + upload_id + ".tmp")
    digest = hashlib.sha256()
    written = 0
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    created = os.fstat(fd)
    try:
        with os.fdopen(fd, "wb") as handle:
            while True:
                chunk = source.read(_BLOCK)
                if chunk is None or len(chunk) > _BLOCK:
                    raise ValueError("invalid document stream block")
                if not chunk:
                    break
                written += len(chunk)
                if written > total:
                    raise ValueError("document exceeds verified stream length")
                digest.update(chunk)
                if handle.write(chunk) != len(chunk):
                    raise OSError("short private publication write")
            if written != total or not hmac.compare_digest(digest.hexdigest(), expected_sha256):
                raise ValueError("document stream integrity mismatch")
            handle.flush()
            os.fsync(handle.fileno())
        if before_publish is not None:
            before_publish()
        current_source, current_target = _private_directory(root, directory, destination.parent)
        if (_identity(current_source) != _identity(source_dir)
                or _identity(current_target) != _identity(target_dir)
                or _identity(temporary.lstat()) != _identity(created)):
            raise ValueError("publication directory or private file changed")
        # Hard linking is atomic and refuses an existing file or symlink.
        # No fallback to replace/copy on filesystems without hard-link support.
        try:
            os.link(temporary, destination, follow_symlinks=False)
        except (OSError, NotImplementedError) as exc:
            # Do not expose paths, raw exceptions, or replace with a weaker rename.
            number = getattr(exc, "errno", None)
            if isinstance(exc, NotImplementedError) or number in {errno.ENOSYS, errno.EOPNOTSUPP}:
                detail = "unsupported"
            else:
                detail = {
                    errno.EACCES: "permission", errno.EPERM: "permission",
                    errno.EXDEV: "cross_device", errno.EEXIST: "exists",
                    errno.ENOSPC: "space", errno.EROFS: "read_only", errno.EINVAL: "invalid",
                }.get(number, "other")
            _LOG.error("document_staging_ambiguous stage=hardlink detail=%s", detail)
            raise
        return written
    finally:
        try:
            if _identity(temporary.lstat()) == _identity(created):
                temporary.unlink()
        except FileNotFoundError:
            pass

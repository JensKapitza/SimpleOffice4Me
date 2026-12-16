"""Advisory space check for a Geofabrik download with known size."""
import errno
import logging
from pathlib import Path
import shutil


def check_download_space(directory: Path, total: int, resume_from: int, partial: Path) -> None:
    """Estimate growth before a new, resumed or restarted download."""
    if not total:
        return
    reclaim = resume_from
    if not resume_from:
        try:
            existing = partial.stat()
        except FileNotFoundError:
            pass
        except OSError:
            return  # The actual open/write still enforces space.
        else:
            blocks = getattr(existing, "st_blocks", None)
            if blocks is None:
                return  # Reclaimable allocation is unknown on this platform.
            # Allocation can exceed logical size. Sparse/shared blocks and quotas
            # can still reduce the space actually reclaimed.
            reclaim = max(existing.st_size, blocks * 512)
    required = max(0, total - reclaim)
    try:
        available = shutil.disk_usage(directory).free
    except OSError:
        return  # The actual write still enforces space.
    if required > available:
        raise ValueError(f"Not enough disk space for OSM download: {required} bytes needed, {available} bytes free")


def disk_exhausted(exc: Exception) -> bool:
    return isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))


def write_download_failure_status(write_status, **values) -> None:
    """A full destination must not mask the error that stopped the download."""
    try:
        write_status(**values)
    except OSError as exc:
        if not disk_exhausted(exc):
            raise


def write_download_completion_status(write_status, **values) -> None:
    """The published PBF is valid even if the status volume is exhausted."""
    try:
        write_status(**values)
    except OSError as exc:
        if not disk_exhausted(exc):
            raise
        logging.getLogger(__name__).warning(
            "OSM-Download abgeschlossen; Status konnte nicht gespeichert werden. Kein neuer Download nötig."
        )

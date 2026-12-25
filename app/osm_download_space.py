"""Advisory space check for a Geofabrik download with known size."""
import errno
import logging
from pathlib import Path
import shutil
import stat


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
            # Logical file length can include holes that won't release disk
            # space. Shared blocks or quotas can still make this an upper estimate.
            reclaim = blocks * 512
    required = max(0, total - reclaim)
    try:
        available = shutil.disk_usage(directory).free
    except OSError:
        return  # The actual write still enforces space.
    if required > available:
        raise ValueError(f"Not enough disk space for OSM download: {required} bytes needed, {available} bytes free")


def disk_exhausted(exc: Exception) -> bool:
    return isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))


def partial_size_for_failure_status(partial: Path) -> int | None:
    """Preserve the download failure when progress cannot be inspected."""
    try:
        info = partial.stat()
    except FileNotFoundError:
        return 0
    except OSError as exc:
        if not disk_exhausted(exc):
            raise
        logging.getLogger(__name__).warning("OSM-Teilgröße wegen Speicherplatz oder Quote nicht ermittelbar.")
        return None
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


def write_download_failure_status(write_status, **values) -> bool:
    """Return false when exhausted status storage makes further attempts unsafe."""
    try:
        write_status(**values)
    except OSError as exc:
        if not disk_exhausted(exc):
            raise
        logging.getLogger(__name__).warning(
            "OSM-Fehlerstatus konnte nicht gespeichert werden. Kein weiterer Downloadversuch."
        )
        return False
    return True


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


def remove_completed_snapshot(identity_path: Path) -> None:
    """Remove a resume marker only after successful PBF publication."""
    try:
        identity_path.unlink(missing_ok=True)
    except OSError as exc:
        if not disk_exhausted(exc):
            raise
        logging.getLogger(__name__).warning(
            "OSM-Download abgeschlossen; Snapshot-Marker konnte nicht entfernt werden. Kein neuer Download nötig."
        )

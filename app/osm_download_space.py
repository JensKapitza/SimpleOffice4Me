"""Advisory space check for a Geofabrik download with known size."""
import errno
import logging
from pathlib import Path
import shutil


def check_download_space(directory: Path, total: int, resume_from: int, has_partial: bool) -> None:
    """Only estimate growth of a new file or a verified resumed snapshot."""
    if not total or (has_partial and not resume_from):
        return  # A restart may free space when replacing the partial file.
    required = total - resume_from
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

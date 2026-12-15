"""Advisory space check for a Geofabrik download with known size."""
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

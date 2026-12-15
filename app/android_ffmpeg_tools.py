"""Expose only FFmpeg tools installed in the native Android APK directory."""
from pathlib import Path
import os
import stat

_TOOL_NAMES = {"ffmpeg": "libffmpeg_tool.so", "ffprobe": "libffprobe_tool.so"}
_directory: Path | None = None


def register_apk_directory(value: str) -> None:
    """Receive ApplicationInfo.nativeLibraryDir from the trusted Java bootstrap."""
    global _directory
    _directory = None
    if not value:
        return
    try:
        path = Path(value)
        if path.is_absolute():
            candidate = path.resolve(strict=True)
            if candidate.is_dir():
                _directory = candidate
    except (OSError, RuntimeError, ValueError):
        pass


def resolve_apk_tool(name: str) -> str | None:
    filename = _TOOL_NAMES.get(name)
    if _directory is None or filename is None:
        return None
    path = _directory / filename
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size <= 4 or not os.access(path, os.X_OK):
            return None
        with path.open("rb") as stream:
            if stream.read(4) != b"\x7fELF":
                return None
    except (OSError, ValueError):
        return None
    return str(path)

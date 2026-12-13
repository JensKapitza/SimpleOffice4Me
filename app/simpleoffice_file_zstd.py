"""Optional Zstandard encoding for bounded, in-memory PhasePack layouts."""
from __future__ import annotations

import shutil
import subprocess

MODE = 13
MAX_LAYOUT = 8 * 1024 * 1024 + 24


def encode(layout: bytes, binary: str) -> bytes | None:
    if not 8 <= len(layout) <= MAX_LAYOUT:
        return None
    try:
        # Fixed options, no user filename, executable resolved from the server PATH.
        result = subprocess.run(
            [binary, "-q", "--single-thread", "-19", "--no-check", f"--stream-size={len(layout)}", "-c"],
            input=layout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if not 9 <= len(result) <= MAX_LAYOUT or not result.startswith(b"\x28\xb5\x2f\xfd"):
        return None
    descriptor = result[4]
    # The offline consumer accepts a single segment and rejects external dictionaries.
    flag = descriptor >> 6
    if (descriptor & 63) != 32 or flag == 3:
        return None
    width = 1 << flag
    frame_size = int.from_bytes(result[5:5 + width], "little") + (256 if width == 2 else 0)
    return result if frame_size == len(layout) else None


def encoder() -> str | None:
    return shutil.which("zstd")

"""Report actual ARM64 native media payload from the disposable rehearsal APK."""
from __future__ import annotations

import argparse
import hashlib
import struct
from pathlib import Path
from typing import BinaryIO
import zipfile

from tools.verify_project_release_apk import BLOCKED_PERMISSION


_MEDIA = (
    "libffmpeg_tool.so", "libffprobe_tool.so", "libsoffmpeg_avcodec.so",
    "libsoffmpeg_avfilter.so", "libsoffmpeg_avformat.so", "libsoffmpeg_avutil.so",
    "libsoffmpeg_swresample.so", "libsoffmpeg_swscale.so", "libsimpleoffice_ocr.so",
    "libsimpleoffice_piper.so", "libonnxruntime.so",
)


def inventory(apk: str | BinaryIO) -> dict[str, str]:
    with zipfile.ZipFile(apk) as archive:
        native = [entry for entry in archive.infolist() if entry.filename.startswith("lib/") and not entry.is_dir()]
        if any(not entry.filename.startswith("lib/arm64-v8a/") for entry in native):
            raise ValueError("Unexpected native ABI in ARM64 rehearsal APK")
        if len({entry.filename for entry in native}) != len(native):
            raise ValueError("Duplicate native library in ARM64 rehearsal APK")
        results = {}
        for name in sorted(_MEDIA):
            path = f"lib/arm64-v8a/{name}"
            with archive.open(path) as library:
                header = library.read(64)
                if (header[:7] != b"\x7fELF\x02\x01\x01" or len(header) != 64
                        or struct.unpack_from("<H", header, 18)[0] != 183):
                    raise ValueError(f"{name} is not AArch64 ELF64")
                library.seek(0)
                results[name] = hashlib.file_digest(library, "sha256").hexdigest()
    return results


def check_permissions(permissions: str) -> None:
    if BLOCKED_PERMISSION.search(permissions):
        raise ValueError("Rehearsal APK must not request SMS, MMS or WAP push permissions")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk")
    parser.add_argument("--permissions", type=Path, required=True, help="aapt dump permissions output")
    args = parser.parse_args(argv)
    try:
        check_permissions(args.permissions.read_text(encoding="utf-8"))
        hashes = inventory(args.apk)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Android media rehearsal validation failed: {exc}\n")
    for library, digest in hashes.items():
        print(f"{digest}  {library}")


if __name__ == "__main__":
    main()

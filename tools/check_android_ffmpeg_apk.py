"""Check that the APK ships exactly the staged and source-attributed FFmpeg files."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import sys
import zipfile


_NATIVE_NAMES = frozenset({"libffmpeg_tool.so", "libffprobe_tool.so"} | {
    f"libsoffmpeg_{item}.so" for item in ("avcodec", "avfilter", "avformat", "avutil", "swresample", "swscale")
})
_NOTICES = ("COPYING.LGPLv2.1", "LICENSE.md", "SHA256SUMS")
_ELF_MACHINE = {"arm64-v8a": 183, "x86_64": 62}  # EM_AARCH64, EM_X86_64
_ELF64_HEADER_SIZE = 64


def validate(apk: Path, staged: Path, notice: Path, abi: str) -> None:
    if abi not in _ELF_MACHINE:
        raise ValueError("unapproved FFmpeg ABI")
    native = {f"lib/{abi}/{name}": staged / abi / name for name in _NATIVE_NAMES}
    license_files = {f"assets/android-ffmpeg/{name}": notice / "android-ffmpeg" / name for name in _NOTICES}
    with zipfile.ZipFile(apk) as archive:
        actual = [
            entry.filename for entry in archive.infolist()
            if entry.filename.startswith("lib/") and entry.filename.rsplit("/", 1)[-1] in _NATIVE_NAMES
        ]
        if len(actual) != len(native) or set(actual) != set(native):
            raise ValueError("missing, duplicate or wrong-ABI APK FFmpeg payload")
        for entry, source in {**native, **license_files}.items():
            matches = [item for item in archive.infolist() if item.filename == entry]
            if len(matches) != 1 or matches[0].file_size <= 4 or matches[0].file_size != source.stat().st_size:
                raise ValueError(f"invalid APK payload size: {source.name}")
            with archive.open(matches[0]) as installed, source.open("rb") as staged_data:
                if entry in native:
                    # An APK directory name alone does not establish a payload's ABI.
                    header = installed.read(_ELF64_HEADER_SIZE)
                    if (len(header) != _ELF64_HEADER_SIZE
                            or header[:7] != b"\x7fELF\x02\x01\x01"
                            or struct.unpack_from("<H", header, 18)[0] != _ELF_MACHINE[abi]):
                        raise ValueError(f"APK FFmpeg ELF ABI mismatch for {abi}: {source.name}")
                    installed.seek(0)
                if hashlib.file_digest(installed, "sha256").digest() != hashlib.file_digest(staged_data, "sha256").digest():
                    raise ValueError(f"APK payload differs from verified staging: {source.name}")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m tools.check_android_ffmpeg_apk APK")
    validate(Path(sys.argv[1]), Path(os.environ["SIMPLEOFFICE_ANDROID_FFMPEG_JNILIBS"]),
             Path(os.environ["SIMPLEOFFICE_ANDROID_FFMPEG_NOTICE"]), os.environ["SIMPLEOFFICE_ANDROID_ABI"])
    print("android_ffmpeg_apk_payload=pass")


if __name__ == "__main__":
    main()

"""Verify the Android Piper payload before installing an acceptance APK."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import zipfile


_ESPEAK = "android-piper/espeak-data-v1.bundle"
_VOICE = "de_DE-thorsten_scratch-medium.onnx"
_MAX_MEMBER = 128 * 1024 * 1024


def _member(archive: zipfile.ZipFile, name: str) -> zipfile.ZipInfo:
    matches = [entry for entry in archive.infolist() if entry.filename == name]
    if len(matches) != 1:
        similar = [
            entry.filename[:160] for entry in archive.infolist()
            if entry.filename.startswith("assets/android-piper/")
        ][:12] if name.startswith("assets/android-piper/") else []
        detail = f"; Piper asset entries: {similar!r}" if similar else ""
        raise ValueError(f"{name}: expected exactly one APK entry, found {len(matches)}{detail}")
    entry = matches[0]
    if not 0 < entry.file_size <= _MAX_MEMBER:
        raise ValueError(f"{name}: invalid APK entry size")
    return entry


def _compare_asset(archive: zipfile.ZipFile, name: str, staged: Path) -> None:
    if not staged.is_file() or not 0 < staged.stat().st_size <= _MAX_MEMBER:
        raise ValueError(f"{name}: missing or invalid staged file")
    entry = _member(archive, name)
    with staged.open("rb") as source, archive.open(entry) as actual:
        if entry.file_size != staged.stat().st_size or (
            hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(actual, "sha256").digest()
        ):
            raise ValueError(f"{name}: APK does not contain the staged bytes")


def verify(apk: Path, stage: Path, *, smoke: bool, test_apk: Path | None) -> None:
    with zipfile.ZipFile(apk) as main:
        for lib in ("libsimpleoffice_piper.so", "libonnxruntime.so"):
            _member(main, f"lib/arm64-v8a/{lib}")
        _compare_asset(main, f"assets/{_ESPEAK}", stage / "assets" / _ESPEAK)
        if smoke:
            voice = main
        else:
            if any(_VOICE in entry.filename for entry in main.infolist()):
                raise ValueError("the German voice fixture must not be in the ordinary APK")
            if test_apk is None:
                raise ValueError("the instrumentation APK is required")
            voice = zipfile.ZipFile(test_apk)
        try:
            for name in (_VOICE, _VOICE + ".json"):
                _compare_asset(voice, f"assets/{name}", stage / "fixture" / name)
        finally:
            if voice is not main:
                voice.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("stage", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--smoke", action="store_true")
    mode.add_argument("--test-apk", type=Path)
    args = parser.parse_args()
    try:
        verify(args.apk, args.stage, smoke=args.smoke, test_apk=args.test_apk)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Android Piper APK payload check failed: {exc}\n")
    print("Verified staged Android Piper assets and ARM64 library entries")


if __name__ == "__main__":
    main()

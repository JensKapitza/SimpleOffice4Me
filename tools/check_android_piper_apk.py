"""Verify the Android Piper payload before installing an acceptance APK."""
from __future__ import annotations

import argparse
import hashlib
import struct
from pathlib import Path
import zipfile


_ESPEAK = "android-piper/espeak-data-v1.bundle"
_VOICE = "de_DE-thorsten_scratch-medium.onnx"
# Exact pins from stage_android_piper_test_voice.sh, checked by regression.
# The release gate does not need to fetch or stage these test files.
_PINNED_FIXTURE_BYTES = {
    _VOICE: (63516051, "96704e8b515096e84662182599e6c955eb3c5a10341b15619c18eff92ef83f75"),
    _VOICE + ".json": (5033, "d5909431612ff35daa899ed89c26fffa0de037a64559a9e4aecd80c7fddb9c41"),
}
_MAX_MEMBER = 128 * 1024 * 1024
_MAX_FIXTURE_CANDIDATES = 128
_MAX_FIXTURE_SCAN_BYTES = 256 * 1024 * 1024
_LIBRARIES = ("libsimpleoffice_piper.so", "libonnxruntime.so")
_RELEASE_ASSETS = (
    _ESPEAK,
    "android-piper/licenses/Piper-COPYING",
    "android-piper/licenses/eSpeak-NG-COPYING",
    "android-piper/licenses/ONNX-LICENSE",
    "android-piper/licenses/ONNX-ThirdPartyNotices.txt",
    "android-piper/licenses/versions.txt",
)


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


def _compare_asset(
    archive: zipfile.ZipFile, name: str, staged: Path, *, aarch64: bool = False,
) -> None:
    if not staged.is_file() or not 0 < staged.stat().st_size <= _MAX_MEMBER:
        raise ValueError(f"{name}: missing or invalid staged file")
    entry = _member(archive, name)
    with staged.open("rb") as source, archive.open(entry) as actual:
        if aarch64:
            header = actual.read(64)
            if (len(header) != 64 or header[:7] != b"\x7fELF\x02\x01\x01"
                    or struct.unpack_from("<H", header, 18)[0] != 183):
                raise ValueError(f"{name}: not AArch64 ELF64")
            actual.seek(0)
        if entry.file_size != staged.stat().st_size or (
            hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(actual, "sha256").digest()
        ):
            raise ValueError(f"{name}: APK does not contain the staged bytes")


def verify(apk: Path, stage: Path, *, smoke: bool, test_apk: Path | None) -> None:
    with zipfile.ZipFile(apk) as main:
        for lib in _LIBRARIES:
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


def _check_fixture_copies(
    apk: zipfile.ZipFile, entries: list[zipfile.ZipInfo], stage: Path,
) -> int:
    references: dict[int, set[bytes]] = {}
    for size, digest in _PINNED_FIXTURE_BYTES.values():
        references.setdefault(size, set()).add(bytes.fromhex(digest))
    count = 0
    for name in (_VOICE, _VOICE + ".json"):
        path = stage / "fixture" / name
        if not path.exists():
            continue
        if not path.is_file() or not 0 < (size := path.stat().st_size) <= _MAX_MEMBER:
            raise ValueError("Invalid trusted Piper reference fixture")
        with path.open("rb") as source:
            references.setdefault(size, set()).add(hashlib.file_digest(source, "sha256").digest())
        count += 1
    candidates = [entry for entry in entries if entry.file_size in references]
    if (len(candidates) > _MAX_FIXTURE_CANDIDATES
            or sum(entry.file_size for entry in candidates) > _MAX_FIXTURE_SCAN_BYTES):
        raise ValueError("Piper fixture scan budget exceeded")
    for entry in candidates:
        with apk.open(entry) as source:
            if hashlib.file_digest(source, "sha256").digest() in references[entry.file_size]:
                raise ValueError("The release APK contains known fixture bytes")
    return count


def verify_release(apk: Path, stage: Path) -> int:
    """Verify staged Piper bytes, not signing, runtime behavior, or license approval."""
    with zipfile.ZipFile(apk) as main:
        entries = [item for item in main.infolist() if not item.is_dir()]
        expected_assets = {f"assets/{name}" for name in _RELEASE_ASSETS}
        for item in entries:
            name = item.filename
            folded = name.casefold()
            if "\\" in name or any(part in {"", ".", ".."} for part in name.split("/")):
                raise ValueError("Unsafe APK member path in release inventory")
            if folded.startswith("lib/") and not name.startswith("lib/arm64-v8a/"):
                raise ValueError("Unexpected native ABI in ARM64 release payload")
            if _VOICE.casefold() in folded:
                raise ValueError("The voice fixture must not be in the release APK")
            if folded.startswith("assets/android-piper/") and name not in expected_assets:
                raise ValueError("Unexpected Piper asset in the release APK")
        for lib in _LIBRARIES:
            _compare_asset(main, f"lib/arm64-v8a/{lib}", stage / "jni" / "arm64-v8a" / lib, aarch64=True)
        for name in _RELEASE_ASSETS:
            _compare_asset(main, f"assets/{name}", stage / "assets" / name)
        return _check_fixture_copies(main, entries, stage)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("stage", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--smoke", action="store_true")
    mode.add_argument("--test-apk", type=Path)
    mode.add_argument("--release-inventory", action="store_true", help="verify a release without a test voice")
    args = parser.parse_args()
    try:
        if args.release_inventory:
            fixture_count = verify_release(args.apk, args.stage)
        else:
            verify(args.apk, args.stage, smoke=args.smoke, test_apk=args.test_apk)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Android Piper APK payload check failed: {exc}\n")
    if args.release_inventory:
        evidence = f"canonical fixture names absent; checked for copies of {len(_PINNED_FIXTURE_BYTES)} pinned fixture files"
        if fixture_count:
            evidence += f"; {fixture_count} staged reference file(s) also checked"
        print(f"Verified exact staged Android Piper release payload ({evidence})")
    else:
        print("Verified staged Android Piper assets and ARM64 library entries")


if __name__ == "__main__":
    main()

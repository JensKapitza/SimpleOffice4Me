"""Bind a Piper corresponding-source archive to a verified ordinary Android APK.

This does not sign, install, or publish anything. The caller must enforce the
APK signer, exact staged native inventory, and trusted workflow provenance.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import tarfile
from tempfile import NamedTemporaryFile
import zipfile


BUNDLE = "SimpleOffice4Me-Android-Piper-source.tar.gz"
RECEIPT = "SimpleOffice4Me-Android-Piper-source.json"
APK_NAME = re.compile(r"SimpleOffice4Me-Android-arm64-RELEASE-[0-9]{8}-[0-9]+[.]apk")
SHA = re.compile(r"[a-f0-9]{40}")
MAX_FILE = 1024 * 1024 * 1024
MAX_EXPANDED = 2 * MAX_FILE
MAX_MEMBERS = 100_000
MAX_MEMBER = 128 * 1024 * 1024
MAX_NOTICE = 4 * 1024 * 1024
NOTICES = ("Piper-COPYING", "eSpeak-NG-COPYING", "ONNX-LICENSE", "ONNX-ThirdPartyNotices.txt", "versions.txt")
RECIPES = ("tools/build_android_piper.sh", "tools/fetch_android_piper_onnx.sh",
           "android/apk/app/src/main/cpp/piper/CMakeLists.txt",
           "android/apk/app/src/main/cpp/piper/android_piper.cpp",
           "android/apk/app/src/main/cpp/piper/native_acceptance.cpp")
APK_MEMBERS = ("lib/arm64-v8a/libsimpleoffice_piper.so", "lib/arm64-v8a/libonnxruntime.so",
               "assets/android-piper/espeak-data-v1.bundle",
               *(f"assets/android-piper/licenses/{name}" for name in NOTICES))
UPSTREAM_REQUIRED = ("python-app/upstream/piper1-gpl/libpiper/src/piper.cpp",
                     "python-app/upstream/espeak-ng/CMakeLists.txt")


@contextmanager
def _opened(path: Path, limit: int = MAX_FILE):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        initial = os.fstat(descriptor)
        current = path.lstat()
        if (not stat.S_ISREG(initial.st_mode) or not stat.S_ISREG(current.st_mode)
                or not os.path.samestat(initial, current) or not 1 <= initial.st_size <= limit):
            raise ValueError(f"Missing, invalid or oversized Piper release file: {path.name}")
        with os.fdopen(descriptor, "rb", closefd=False) as source:
            yield source, initial.st_size
        final = os.fstat(descriptor)
        if (not os.path.samestat(final, path.lstat()) or final.st_size != initial.st_size
                or final.st_mtime_ns != initial.st_mtime_ns or final.st_ctime_ns != initial.st_ctime_ns):
            raise ValueError(f"Piper release input changed while reading: {path.name}")
    finally:
        os.close(descriptor)


def _digest(path: Path, limit: int = MAX_FILE) -> str:
    result = hashlib.sha256()
    with _opened(path, limit) as (source, remaining):
        while remaining:
            block = source.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValueError(f"Truncated Piper release file: {path.name}")
            result.update(block)
            remaining -= len(block)
        if source.read(1):
            raise ValueError(f"Piper release file grew while reading: {path.name}")
    return result.hexdigest()


def _apk_inventory(apk: Path) -> tuple[dict[str, str], dict[str, str]]:
    inventory, notices = {}, {}
    with _opened(apk) as (apk_file, _), zipfile.ZipFile(apk_file) as archive:
        for name in APK_MEMBERS:
            items = [entry for entry in archive.infolist() if entry.filename == name]
            if len(items) != 1 or not 0 < items[0].file_size <= MAX_MEMBER:
                raise ValueError(f"Missing, duplicate or oversized APK Piper member: {name}")
            with archive.open(items[0]) as source:
                inventory[name] = hashlib.file_digest(source, "sha256").hexdigest()
            if "/licenses/" in name:
                if items[0].file_size > MAX_NOTICE:
                    raise ValueError("Oversized Piper notice")
                notices["python-app/licenses/" + Path(name).name] = inventory[name]
    return inventory, notices


def _check_archive(bundle: Path, notices: dict[str, str], checkout: Path) -> None:
    expected = dict(notices)
    for recipe in RECIPES:
        expected["python-app/" + recipe] = _digest(checkout / recipe, MAX_NOTICE)
    # The upstream project license copies must also match the APK notices.
    expected["python-app/upstream/piper1-gpl/COPYING"] = notices["python-app/licenses/Piper-COPYING"]
    expected["python-app/upstream/espeak-ng/COPYING"] = notices["python-app/licenses/eSpeak-NG-COPYING"]
    required = set(expected) | set(UPSTREAM_REQUIRED)
    seen: set[str] = set()
    expanded = 0
    with _opened(bundle) as (bundle_file, _), tarfile.open(fileobj=bundle_file, mode="r|gz") as archive:
        for member in archive:
            name = member.name.rstrip("/") if member.isdir() else member.name
            path = PurePosixPath(name)
            if (not name or name.startswith("/") or "\\" in name or
                    any(part in {"", ".", ".."} for part in name.split("/")) or
                    path.parts[0] != "python-app" or name in seen):
                raise ValueError("Unsafe or duplicate Piper source member")
            seen.add(name)
            if len(seen) > MAX_MEMBERS or member.size < 0 or member.size > MAX_MEMBER:
                raise ValueError("Piper source archive scan budget exceeded")
            expanded += member.size
            if expanded > MAX_EXPANDED:
                raise ValueError("Piper source archive scan budget exceeded")
            if member.issym() or member.islnk():
                # No extraction. Still reject links leaving the source tree.
                target = member.linkname
                anchor = posixpath.dirname(name) if member.issym() else ""
                normalized = posixpath.normpath(posixpath.join(anchor, target))
                if (not target or target.startswith("/") or "\\" in target or
                        not (normalized == "python-app" or normalized.startswith("python-app/"))):
                    raise ValueError("Unsafe Piper source link")
            elif not member.isfile() and not member.isdir():
                raise ValueError("Unexpected Piper source archive member type")
            if name not in required:
                continue
            if not member.isfile() or not member.size:
                raise ValueError("Missing or invalid required Piper source member")
            if name in expected:
                if member.size > MAX_NOTICE:
                    raise ValueError("Oversized Piper source notice or recipe")
                source = archive.extractfile(member)
                if source is None or hashlib.file_digest(source, "sha256").hexdigest() != expected[name]:
                    raise ValueError(f"Piper source member differs from APK or trusted checkout: {name}")
            required.remove(name)
    if required:
        raise ValueError("Incomplete Piper corresponding-source archive")


def evidence(apk: Path, bundle: Path, checkout: Path, commit: str) -> dict:
    if not APK_NAME.fullmatch(apk.name) or bundle.name != BUNDLE or not SHA.fullmatch(commit):
        raise ValueError("Unexpected Piper release identity")
    try:
        checked_commit = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"], check=True,
            capture_output=True, text=True, timeout=15,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Invalid trusted Piper build checkout") from exc
    if checked_commit != commit:
        raise ValueError("Piper source checkout is not the expected build commit")
    apk_hash, source_hash = _digest(apk), _digest(bundle)
    inventory, notices = _apk_inventory(apk)
    _check_archive(bundle, notices, checkout)
    if _digest(apk) != apk_hash or _digest(bundle) != source_hash:
        raise ValueError("Piper release inputs changed during verification")
    return {"schema": 1, "commit": commit, "apk": apk.name, "apk_sha256": apk_hash,
            "source": bundle.name, "source_sha256": source_hash, "piper_members": inventory}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("stage", "verify"))
    parser.add_argument("apk", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trusted-checkout", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    receipt = args.directory / RECEIPT
    try:
        # Stage callers copy the fixed corresponding-source filename into the
        # exclusively owned staging directory, then run this before collection.
        actual = evidence(args.apk, args.directory / BUNDLE, args.trusted_checkout, args.commit)
        if args.mode == "stage":
            # Install an exclusive, complete receipt only after verification.
            temporary = None
            try:
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.directory,
                                        prefix=".piper-source-", delete=False) as target:
                    temporary = Path(target.name)
                    target.write(json.dumps(actual, sort_keys=True) + "\n")
                    target.flush()
                    os.fsync(target.fileno())
                os.link(temporary, receipt)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        else:
            with _opened(receipt, MAX_NOTICE) as (source, size):
                data = source.read(size + 1)
                if len(data) != size:
                    raise ValueError("Piper source receipt changed while reading")
                expected = json.loads(data)
            if expected != actual:
                raise ValueError("Piper source receipt does not match the verified APK and archive")
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Android Piper release source validation failed: {exc}\n")
    print("Piper release source receipt matches the APK and trusted build inputs.")


if __name__ == "__main__":
    main()

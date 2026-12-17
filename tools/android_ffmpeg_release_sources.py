"""Assemble an APK-bound corresponding-source archive for Android FFmpeg."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import zipfile


RECIPES = ("build_android_ffmpeg.sh", "stage_android_ffmpeg_jnilibs.sh")
FIXED_FILES = ("COPYING.LGPLv2.1", "LICENSE.md", "SHA256SUMS", "signer.asc", *RECIPES)
RECEIPT = "SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS"
BUNDLE = "SimpleOffice4Me-Android-FFmpeg-source.tar"
ZIP_NOTICE = "assets/android-ffmpeg/"
RECORD = re.compile(rb"([0-9a-f]{64})  (ffmpeg-[0-9]+\.[0-9]+(?:\.[0-9]+)?\.tar\.xz)\n")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def regular(path: Path, limit: int) -> Path:
    if path.is_symlink() or not path.is_file() or not 1 <= path.stat().st_size <= limit:
        raise ValueError(f"Missing, invalid or oversized FFmpeg release file: {path.name}")
    return path


def require_notice(archive: zipfile.ZipFile, name: str, expected: bytes) -> None:
    entries = [item for item in archive.infolist() if item.filename == ZIP_NOTICE + name]
    if len(entries) != 1 or entries[0].file_size != len(expected) or archive.read(entries[0]) != expected:
        raise ValueError(f"Signed APK is not bound to the staged FFmpeg notice: {name}")


def _open_staging_source(path: str, flags: int) -> int:
    # Reject symlinks and avoid waiting for a writer if a FIFO replaces a source.
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        current = os.lstat(path)
        if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode) or
                not os.path.samestat(opened, current)):
            raise ValueError(f"Invalid FFmpeg release file: {Path(path).name}")
    except (OSError, ValueError):
        os.close(fd)
        raise
    return fd


def _read_checked_file(path: Path, limit: int) -> bytes:
    regular(path, limit)
    with open(path, "rb", opener=_open_staging_source) as stream:
        if not 1 <= os.fstat(stream.fileno()).st_size <= limit:
            raise ValueError(f"Missing, invalid or oversized FFmpeg release file: {path.name}")
        raw = stream.read(limit + 1)
    if not 1 <= len(raw) <= limit:
        raise ValueError(f"Missing, invalid or oversized FFmpeg release file: {path.name}")
    return raw


def stage(apk: Path, source: Path, output: Path) -> tuple[Path, Path]:
    """Pair only the known, complete pinned source material with this APK."""
    if source.is_symlink() or not source.is_dir() or output.is_symlink() or not output.is_dir():
        raise ValueError("Invalid source or output directory")
    regular(apk, 2 * 1024**3 - 1)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,180}\.apk", apk.name):
        raise ValueError("Invalid APK basename for source receipt")
    checksum = _read_checked_file(source / "SHA256SUMS", 256)
    record = RECORD.fullmatch(checksum)
    if not record:
        raise ValueError("Invalid corresponding-source record")
    tar_name = record[2].decode("ascii")
    upstream = regular(source / tar_name, 128 * 1024**2)
    if digest(upstream) != record[1].decode("ascii"):
        raise ValueError("FFmpeg source archive does not match the recorded SHA-256")
    inputs = [regular(source / name, 1024**2) for name in (*FIXED_FILES, tar_name + ".asc")]
    original_apk = digest(apk)
    notices = {"SHA256SUMS": checksum}
    for name in ("COPYING.LGPLv2.1", "LICENSE.md"):
        notices[name] = _read_checked_file(source / name, 1024**2)
    with zipfile.ZipFile(apk) as archive:
        for name, expected in notices.items():
            require_notice(archive, name, expected)
    bundle, receipt = output / BUNDLE, output / RECEIPT
    if any(path.exists() or path.is_symlink() for path in (bundle, receipt)):
        raise ValueError("FFmpeg release artifacts already exist")
    with TemporaryDirectory(prefix=".android-ffmpeg-source-", dir=output) as temp:
        stage_root = Path(temp)
        candidate = stage_root / BUNDLE
        check = stage_root / RECEIPT
        with tarfile.open(candidate, "x", format=tarfile.USTAR_FORMAT) as archive:
            for member in sorted([*inputs, upstream]):
                with open(member, "rb", opener=_open_staging_source) as stream:
                    opened = os.fstat(stream.fileno())
                    limit = 128 * 1024**2 if member == upstream else 1024**2
                    if not stat.S_ISREG(opened.st_mode) or not 1 <= opened.st_size <= limit:
                        raise ValueError(f"Missing, invalid or oversized FFmpeg release file: {member.name}")
                    info = tarfile.TarInfo(member.name)
                    info.size, info.mode = opened.st_size, 0o644
                    archive.addfile(info, stream)
        # Check the copied bytes, not the mutable inputs, before publishing.
        with tarfile.open(candidate, "r:") as archive:
            for name, expected in notices.items():
                with archive.extractfile(name) as stream:
                    if stream.read(len(expected) + 1) != expected:
                        raise ValueError(f"FFmpeg notice changed while preparing the source bundle: {name}")
            with archive.extractfile(tar_name) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != record[1].decode("ascii"):
                    raise ValueError("FFmpeg source changed while preparing the source bundle")
        if digest(apk) != original_apk:
            raise ValueError("APK changed while preparing the source bundle")
        check.write_text(f"{original_apk}  {apk.name}\n{digest(candidate)}  {bundle.name}\n", encoding="ascii")
        os.link(candidate, bundle)
        try:
            os.link(check, receipt)
        except OSError:
            bundle.unlink()
            raise
    return bundle, receipt


def verify_upstream_signature(archive: tarfile.TarFile, members: dict[str, tarfile.TarInfo],
                              upstream: str, builder: Path) -> None:
    pins = re.findall(rb"^fingerprint=([0-9A-F]{40})$", builder.read_bytes(), re.MULTILINE)
    if len(pins) != 1:
        raise ValueError("Trusted FFmpeg builder does not contain one signing fingerprint")
    with TemporaryDirectory(prefix="office-ffmpeg-verify-") as scratch:
        root = Path(scratch)
        keys = root / "keys"
        keys.mkdir(mode=0o700)
        for name, local in (("signer.asc", "signer.asc"), (upstream + ".asc", "source.asc"),
                            (upstream, "source.tar.xz")):
            with archive.extractfile(members[name]) as source, (root / local).open("xb") as target:
                shutil.copyfileobj(source, target, 64 * 1024)
        gpg = ["gpg", "--no-options", "--homedir", str(keys), "--batch", "--no-tty",
               "--no-autostart", "--no-auto-key-retrieve", "--no-auto-key-import"]
        try:
            subprocess.run([*gpg, "--import", str(root / "signer.asc")], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
            result = subprocess.run(
                [*gpg, "--status-fd", "1", "--verify", str(root / "source.asc"), str(root / "source.tar.xz")],
                check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("FFmpeg detached signature could not be verified with local GnuPG") from exc
        signers = re.findall(rb"^\[GNUPG:\] VALIDSIG ([0-9A-F]{40}) ", result.stdout, re.MULTILINE)
        if signers != pins:
            raise ValueError("FFmpeg detached signature does not match the signing fingerprint")


def verify_archive_contents(apk: Path, bundle: Path, trusted_checkout: Path) -> None:
    """Compare the archived native source with the notice embedded in the verified APK."""
    with zipfile.ZipFile(apk) as packaged:
        record_name = ZIP_NOTICE + "SHA256SUMS"
        records = [item for item in packaged.infolist() if item.filename == record_name]
        if len(records) != 1 or not 1 <= records[0].file_size <= 256:
            raise ValueError("Invalid FFmpeg source record in APK")
        checksum = packaged.read(records[0])
        record = RECORD.fullmatch(checksum)
        if not record:
            raise ValueError("Invalid FFmpeg source record in APK")
        upstream = record[2].decode("ascii")
        names = {*FIXED_FILES, upstream, upstream + ".asc"}
        with tarfile.open(bundle, "r:") as archive:
            members = {}
            for member in archive:
                limit = 128 * 1024**2 if member.name == upstream else 1024**2
                if (member.name not in names or member.name in members or
                        member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE) or
                        member.pax_headers or not 1 <= member.size <= limit):
                    raise ValueError("Unexpected entry in Android FFmpeg source archive")
                members[member.name] = member
            if members.keys() != names:
                raise ValueError("Android FFmpeg corresponding source is incomplete")
            for name in ("SHA256SUMS", "COPYING.LGPLv2.1", "LICENSE.md"):
                with archive.extractfile(members[name]) as stream:
                    require_notice(packaged, name, stream.read())
            with archive.extractfile(members[upstream]) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != record[1].decode("ascii"):
                    raise ValueError("Archived FFmpeg source differs from the APK's recorded SHA-256")
            for name in RECIPES:
                trusted = regular(trusted_checkout / "tools" / name, 1024**2)
                with archive.extractfile(members[name]) as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != digest(trusted):
                        raise ValueError(f"Archived FFmpeg recipe differs from the trusted checkout: {name}")
            verify_upstream_signature(archive, members, upstream, trusted_checkout / "tools" / RECIPES[0])


def _receipt_text(apk: Path, bundle: Path) -> str:
    apk_hash = digest(regular(apk, 2 * 1024**3 - 1))
    bundle_hash = digest(regular(bundle, 140 * 1024**2))
    return f"{apk_hash}  {apk.name}\n{bundle_hash}  {bundle.name}\n"


def _read_receipt(path: Path) -> str:
    # Keep the existing universal-newline behavior while bounding the read.
    return _read_checked_file(path, 512).decode("ascii").replace("\r\n", "\n").replace("\r", "\n")


def verify(apk: Path, directory: Path, *, trusted_checkout: Path) -> tuple[Path, Path]:
    bundle = directory / BUNDLE
    receipt = directory / RECEIPT
    received = _read_receipt(receipt)
    expected = _receipt_text(apk, bundle)
    if received != expected:
        raise ValueError("FFmpeg source receipt does not match the APK and source bundle")
    verify_archive_contents(apk, bundle, trusted_checkout)
    # The signature check can take time. Do not accept a replacement artifact
    # or a rewritten receipt merely because its new hashes agree.
    if (_receipt_text(apk, bundle) != expected or
            _read_receipt(receipt) != expected):
        raise ValueError("FFmpeg release artifacts changed during verification")
    return bundle, receipt

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    pack = commands.add_parser("stage")
    check = commands.add_parser("verify")
    for command in (pack, check):
        command.add_argument("apk", type=Path)
        command.add_argument("directory", type=Path)
    pack.add_argument("source", type=Path)
    check.add_argument("--trusted-checkout", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "stage":
            stage(args.apk, args.source, args.directory)
        else:
            verify(args.apk, args.directory, trusted_checkout=args.trusted_checkout)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Android FFmpeg source validation failed: {exc}\n")


if __name__ == "__main__":
    main()

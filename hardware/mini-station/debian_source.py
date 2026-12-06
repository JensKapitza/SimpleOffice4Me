"""Check a Debian Cloud download against its same-origin SHA512SUMS manifest."""
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import tarfile

MAX_DISK = 8 * 1024**3
SHA512 = re.compile(r"[0-9a-fA-F]{128}")


def manifest_hash(manifest, filename):
    """Select only the exact expected filename; reject ambiguous manifest entries."""
    if not re.fullmatch(r"debian-(?:(?:13|14)-raspi-arm64|13-generic-amd64)-daily\.tar\.xz", filename):
        raise ValueError("unexpected Debian image filename")
    with manifest.open("rb") as f:
        raw = f.read(65_537)
    if len(raw) > 65_536:
        raise ValueError("oversized Debian SHA512SUMS")
    hashes = []
    for line in raw.decode("ascii").splitlines():
        if line[130:] == filename and line[128:130] in {"  ", " *"}:
            if SHA512.fullmatch(line[:128]):
                hashes.append(line[:128].lower())
    if len(hashes) != 1:
        raise ValueError("Debian SHA512SUMS must identify exactly one archive checksum")
    return hashes[0]


def extract_archive(archive, manifest, filename, target):
    expected = manifest_hash(manifest, filename)
    with archive.open("rb") as f:
        actual = hashlib.file_digest(f, "sha512").hexdigest()
    if actual != expected:
        raise ValueError("Debian base image SHA-512 mismatch")
    if target.exists() or target.is_symlink():
        raise ValueError("output already exists")
    with tarfile.open(archive, "r:xz") as tar:
        members = [member for member in tar if member.isfile() and
                   Path(member.name).name in {"disk.raw", "disk.img"}]
        if len(members) != 1 or not 64 * 1024 <= members[0].size <= MAX_DISK:
            raise ValueError("expected one bounded Debian disk image")
        # Never extract any archive name to the local filesystem.
        with tar.extractfile(members[0]) as source, target.open("xb") as out:
            shutil.copyfileobj(source, out, 1024 * 1024)
    return actual


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("filename")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(extract_archive(args.archive, args.manifest, args.filename, args.output))

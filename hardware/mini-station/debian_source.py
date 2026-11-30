"""Check a Debian Cloud download against its same-origin build metadata."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import tarfile

MAX_DISK = 8 * 1024**3
SHA512 = re.compile(r"[0-9a-fA-F]{128}")


def metadata_hash(metadata):
    """Accept an explicit SHA512 field, rejecting missing or ambiguous hashes."""
    def walk(node):
        if isinstance(node, dict):
            for key, val in node.items():
                if str(key).lower().replace("-", "").replace("_", "") in {"sha512", "sha512sum", "sha512checksum"}:
                    if isinstance(val, str) and SHA512.fullmatch(val):
                        yield val.lower()
                if isinstance(val, (dict, list)):
                    yield from walk(val)
        elif isinstance(node, list):
            for val in node:
                yield from walk(val)

    hashes = set(walk(metadata))
    if len(hashes) != 1:
        raise ValueError("Debian image metadata must identify exactly one SHA-512")
    return hashes.pop()


def extract_archive(archive, metadata, target):
    with metadata.open("rb") as f:
        raw = f.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("oversized metadata")
    expected = metadata_hash(json.loads(raw))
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
    parser.add_argument("metadata", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(extract_archive(args.archive, args.metadata, args.output))

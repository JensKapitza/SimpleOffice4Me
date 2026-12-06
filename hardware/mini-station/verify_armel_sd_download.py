"""Independently verify downloaded build artifacts without mounting or flashing."""
import hashlib
import json
import lzma
from pathlib import Path
import re
import struct
import sys

IMAGE = "simpleoffice-ministation-trixie-armel-zero-test.img.xz"
FILES = (IMAGE, "build.json", "README.md")
SIZE = 2 * 1024**3


def check(directory):
    root = Path(directory)
    with (root / "SHA256SUMS").open("rb") as source:
        expected = source.read(1025).splitlines()
    if len(expected) != len(FILES):
        raise ValueError("unexpected checksum list")
    for line, name in zip(expected, FILES, strict=True):
        if not re.fullmatch(rb"[0-9a-f]{64}  " + re.escape(name.encode("ascii")), line):
            raise ValueError("unexpected checksum entry")
        with (root / name).open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest().encode("ascii") != line[:64]:
                raise ValueError("downloaded file does not match published checksum")
    metadata = json.loads((root / "build.json").read_text("ascii"))
    if (metadata.get("schema"), metadata.get("architecture"), metadata.get("boot_test"),
            metadata.get("physical_hardware_tested"), metadata.get("uncompressed_size")) != (
                1, "armel", "qemu-raspi0-sd", False, SIZE):
        raise ValueError("invalid image metadata")
    digest = hashlib.sha256()
    count = 0
    with lzma.open(root / IMAGE, "rb") as disk:
        mbr = disk.read(512)
        if len(mbr) != 512 or mbr[510:] != b"\x55\xaa":
            raise ValueError("missing MBR")
        if f"{struct.unpack_from('<I', mbr, 440)[0]:08x}" != metadata.get("disk_id"):
            raise ValueError("wrong MBR identifier")
        boot = struct.unpack_from("<II", mbr, 454)
        data = struct.unpack_from("<II", mbr, 470)
        if (mbr[450], mbr[466], boot, data) != (0x0C, 0x83, (2048, 524288), (526336, 3145728)):
            raise ValueError("unexpected firmware or Debian root partition")
        digest.update(mbr)
        count = len(mbr)
        while block := disk.read(1024 * 1024):
            count += len(block)
            if count > SIZE:
                raise ValueError("oversized uncompressed image")
            digest.update(block)
    if count != SIZE or digest.hexdigest() != metadata.get("uncompressed_sha256"):
        raise ValueError("raw image size or checksum differs")
    print("trixie_armel_sd_download=pass; compressed_and_raw_sha256=yes; mbr=yes")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: verify_armel_sd_download.py ARTIFACT_DIRECTORY")
    check(sys.argv[1])

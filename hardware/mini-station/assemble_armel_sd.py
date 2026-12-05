"""Pack a FAT firmware partition and Debian ext4 root into a new Zero SD file."""
from argparse import ArgumentParser
import os
from pathlib import Path
import re
import shutil
import stat
import struct
from contextlib import contextmanager

SECTOR = 512
ALIGN = 2048
MBR_ENTRY = struct.Struct("<B3sB3sII")
MIN_FAT_SECTORS = 65_536
MAX_PARTITION_SECTORS = 8 * 1024 * 1024  # 4 GiB; also bounds the output.


@contextmanager
def partition(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        metadata = os.fstat(source.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size % SECTOR:
            raise ValueError("use a complete regular, sector-aligned partition image")
        sectors = metadata.st_size // SECTOR
        if not 8192 <= sectors <= MAX_PARTITION_SECTORS:
            raise ValueError("unexpected partition size")
        yield source, sectors


def disk_number(value):
    if re.fullmatch(r"[a-fA-F0-9]{8}", value) is None or value == "00000000":
        raise ValueError("specify a nonzero, eight-digit hexadecimal disk identifier")
    return int(value, 16)


def assemble(boot, root, output, disk_id):
    ident = disk_number(disk_id)
    with partition(boot) as (fat, fat_size), partition(root) as (ext4, root_size):
        boot_sector = fat.read(SECTOR)
        if fat_size < MIN_FAT_SECTORS or boot_sector[82:90] != b"FAT32   " or boot_sector[-2:] != b"\x55\xaa":
            raise ValueError("invalid Pi FAT32 firmware volume")
        ext4.seek(1024 + 56)
        if ext4.read(2) != b"\x53\xef":
            raise ValueError("invalid mountable root volume")
        fat.seek(0)
        ext4.seek(0)
        fat_offset = ALIGN
        root_offset = ((fat_offset + fat_size + ALIGN - 1) // ALIGN) * ALIGN
        marker = bytearray(SECTOR)
        struct.pack_into("<I", marker, 440, ident)
        # CHS is unused by this image. Both volumes are described by their LBA.
        MBR_ENTRY.pack_into(marker, 446, 0, b"\xfe\xff\xff", 0x0C, b"\xfe\xff\xff", fat_offset, fat_size)
        MBR_ENTRY.pack_into(marker, 462, 0, b"\xfe\xff\xff", 0x83, b"\xfe\xff\xff", root_offset, root_size)
        marker[510:512] = b"\x55\xaa"
        out = open(output, "xb")  # Never write an existing file or physical disk.
        try:
            with out:
                out.write(marker)
                out.seek(fat_offset * SECTOR)
                shutil.copyfileobj(fat, out, length=1024 * 1024)
                if out.tell() != (fat_offset + fat_size) * SECTOR:
                    raise ValueError("firmware partition length changed while copying")
                out.seek(root_offset * SECTOR)
                shutil.copyfileobj(ext4, out, length=1024 * 1024)
                if out.tell() != (root_offset + root_size) * SECTOR:
                    raise ValueError("root partition length changed while copying")
        except (OSError, ValueError):
            Path(output).unlink(missing_ok=True)
            raise
    return f"{ident:08x}"


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("firmware", type=Path)
    cli.add_argument("root", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--disk-id", required=True)
    args = cli.parse_args()
    uid = assemble(args.firmware, args.root, args.output, args.disk_id)
    print(f"Boot PARTUUID={uid}-01; root PARTUUID={uid}-02")

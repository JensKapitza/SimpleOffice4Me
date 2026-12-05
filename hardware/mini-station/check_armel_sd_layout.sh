#!/usr/bin/env bash
# Verify a real FAT32/ext4 disk layout without loop devices, mounts or sudo.
set -euo pipefail

src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
cd "$work"
umask 077

# Tiny filesystem fixtures only, not a bootable or distributable image.
disk_id=50f4e365
printf 'root=PARTUUID=%s-02 rootwait ro\n' "$disk_id" > cmdline.txt
mkdir -p files/etc
printf 'PARTUUID=%s-01 /boot/firmware vfat defaults 0 2\n' "$disk_id" >files/etc/fstab
truncate -s 64M boot.fat
mkfs.vfat -F 32 -h 2048 -n BOOTFIXTURE boot.fat >/dev/null
mcopy -i boot.fat cmdline.txt ::cmdline.txt
truncate -s 32M debian.ext4
mkfs.ext4 -q -F -L ROOTFIXTURE -d files debian.ext4
python3 "$src/assemble_armel_sd.py" boot.fat debian.ext4 station.img --disk-id "$disk_id"
sfdisk --json station.img | python3 -c '
import json, sys
layout = json.load(sys.stdin)["partitiontable"]
assert layout["label"] == "dos" and layout["id"] == "0x" + sys.argv[1]
assert layout["sectorsize"] == 512
partitions = layout["partitions"]
assert len(partitions) == 2
for i, (part, kind, size) in enumerate(zip(partitions, ("c", "83"), (131072, 65536)), 1):
    assert part["start"] % 2048 == 0 and part["size"] == size and part["type"] == kind
    with open("station.img", "rb") as source, open(f"recovered-{i}", "xb") as target:
        source.seek(part["start"] * 512)
        for offset in range(0, size, 2048):
            length = min(size - offset, 2048) * 512
            data = source.read(length)
            assert len(data) == length
            target.write(data)
' "$disk_id"
cmp boot.fat recovered-1
cmp debian.ext4 recovered-2
fsck.vfat -n recovered-1
e2fsck -fn recovered-2
mtype -i recovered-1 ::cmdline.txt | cmp cmdline.txt -
debugfs -R 'cat /etc/fstab' recovered-2 | cmp files/etc/fstab -
echo 'trixie_armel_sd_layout=pass; tested FAT32 and ext4 content; board_boot=no'

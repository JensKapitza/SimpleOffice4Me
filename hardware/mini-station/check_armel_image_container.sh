#!/bin/sh
# Read-only probe of the build container, not a board-boot or service check.
set -eu
[ "$#" -le 1 ]
[ "$(id -u)" -ne 0 ]
root=${1:-/}
root=${root%/}
for name in etc/fstab boot/firmware/config.txt boot/firmware/cmdline.txt; do
    [ -f "$root/$name" ] && [ -r "$root/$name" ] && [ -s "$root/$name" ] || exit 1
done
[ -f "$root/usr/bin/python3" ] && [ -s "$root/usr/bin/python3" ] && [ -x "$root/usr/bin/python3" ] || exit 1
[ -f "$root/etc/machine-id" ] && [ -r "$root/etc/machine-id" ] || exit 1
[ ! -s "$root/etc/machine-id" ]

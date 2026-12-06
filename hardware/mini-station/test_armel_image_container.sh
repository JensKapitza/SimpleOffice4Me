#!/usr/bin/env bash
# Synthetic read-only probe fixtures; no Docker, device or network required.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
[[ "$(id -u)" -ne 0 ]]
root="$(mktemp -d)"
trap 'rm -rf -- "$root"' EXIT
mkdir -p "$root/"{etc,boot/firmware,usr/bin}
for name in etc/fstab boot/firmware/config.txt boot/firmware/cmdline.txt; do
  printf 'fixture\n' >"$root/$name"
done
printf '#!/bin/sh\nexit 0\n' >"$root/usr/bin/python3"
chmod 0755 "$root/usr/bin/python3"
: >"$root/etc/machine-id"
probe() { sh "$here/check_armel_image_container.sh" "$root"; }
reject() {
  if probe; then printf 'unexpected success: %s\n' "$1" >&2; exit 1; fi
}
probe
mv "$root/etc/fstab" "$root/etc/fstab.saved"
reject 'missing fstab'
mv "$root/etc/fstab.saved" "$root/etc/fstab"
: >"$root/boot/firmware/cmdline.txt"
reject 'empty cmdline'
printf 'fixture\n' >"$root/boot/firmware/cmdline.txt"
chmod 000 "$root/boot/firmware/config.txt"
reject 'unreadable config'
chmod 0644 "$root/boot/firmware/config.txt"
chmod 0644 "$root/usr/bin/python3"
reject 'non-executable runtime'
chmod 0755 "$root/usr/bin/python3"
mv "$root/usr/bin/python3" "$root/usr/bin/python3.saved"
mkdir "$root/usr/bin/python3"
reject 'directory in place of runtime'
rmdir "$root/usr/bin/python3"
: >"$root/usr/bin/python3"
chmod 0755 "$root/usr/bin/python3"
reject 'empty executable runtime'
rm "$root/usr/bin/python3"
ln -s python3.saved "$root/usr/bin/python3"
probe
printf 'unexpected identity\n' >"$root/etc/machine-id"
reject 'nonempty machine identity'
: >"$root/etc/machine-id"
rm "$root/etc/machine-id"
reject 'missing machine identity'
: >"$root/etc/machine-id"
chmod 000 "$root/etc/machine-id"
reject 'unreadable machine identity'
chmod 0644 "$root/etc/machine-id"
probe
printf 'armel_container_probe_fixtures=pass (3 positive, 9 negative)\n'

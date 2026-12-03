#!/usr/bin/env bash
# Called only by the optional native build, with its newly mounted Debian partition.
set -euo pipefail
root="$(realpath -e -- "${1:?missing new mounted image root}")"
[[ "$root" =~ ^/tmp/simpleoffice-zero2w\.[a-zA-Z0-9]+/root$ && "$(uname -m)" == aarch64 ]]
mountpoint -q -- "$root"
[[ "$(findmnt -rnco SOURCE --target "$root")" =~ ^/dev/loop[0-9]+p[0-9]+$ ]]
sudo grep -Fx VERSION_CODENAME=trixie "$root/etc/os-release"
sudo test ! -e "$root/usr/sbin/policy-rc.d"
sudo test ! -L "$root/usr/sbin/policy-rc.d"
sudo test ! -e "$root/etc/resolv.conf.simpleoffice-build"
sudo test ! -L "$root/etc/resolv.conf.simpleoffice-build"
if sudo test -e "$root/etc/resolv.conf" || sudo test -L "$root/etc/resolv.conf"; then
  sudo mv -- "$root/etc/resolv.conf" "$root/etc/resolv.conf.simpleoffice-build"
fi
sudo install -m 0644 /etc/resolv.conf "$root/etc/resolv.conf"
printf '#!/bin/sh\nexit 101\n' | sudo tee "$root/usr/sbin/policy-rc.d" >/dev/null
sudo chmod 0755 "$root/usr/sbin/policy-rc.d"
# Signed Debian APT indexes and matching package hashes; install with no network.
sudo timeout 240s chroot "$root" /usr/bin/apt-get update -o APT::Update::Error-Mode=any
sudo timeout 240s chroot "$root" /usr/bin/apt-get install -y --no-install-recommends --download-only iw wpasupplicant
sudo timeout 240s unshare --net chroot "$root" /usr/bin/env DEBIAN_FRONTEND=noninteractive \
  /usr/bin/apt-get install -y --no-install-recommends --no-download iw wpasupplicant
sudo chroot "$root" /usr/bin/apt-get clean
sudo rm -- "$root/usr/sbin/policy-rc.d" "$root/etc/resolv.conf"
if sudo test -e "$root/etc/resolv.conf.simpleoffice-build" || sudo test -L "$root/etc/resolv.conf.simpleoffice-build"; then
  sudo mv -- "$root/etc/resolv.conf.simpleoffice-build" "$root/etc/resolv.conf"
fi
# Do not auto-associate. An operator can later explicitly configure and enable this service.
sudo ln -s /dev/null "$root/etc/systemd/system/wpa_supplicant.service"
sudo timeout 20s unshare --net chroot "$root" /usr/sbin/iw --version
sudo timeout 20s unshare --net chroot "$root" /usr/sbin/wpa_supplicant -v
sudo test "$(sudo readlink "$root/etc/systemd/system/wpa_supplicant.service")" = /dev/null

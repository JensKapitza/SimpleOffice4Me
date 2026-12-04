#!/usr/bin/env bash
# Called only by the native builder, on its newly mounted Debian partition.
set -euo pipefail
root="$(realpath -e -- "${1:?missing new mounted image root}")"
[[ "$root" =~ ^/tmp/simpleoffice-zero2w\.[a-zA-Z0-9]+/root$ ]]
mountpoint -q -- "$root"
[[ "$(findmnt -rnco SOURCE --target "$root")" =~ ^/dev/loop[0-9]+p[0-9]+$ ]]
profile="${2:?missing Debian image profile}"
wifi_client="${3:?missing WLAN client flag}"
case "$profile:$wifi_client" in
  trixie-arm64:0|trixie-arm64:1) codename=trixie; arch=aarch64 ;;
  forky-arm64-preview:0) codename=forky; arch=aarch64 ;;
  trixie-amd64-test:0) codename=trixie; arch=x86_64 ;;
  *) exit 2 ;;
esac
[[ "$(uname -m)" == "$arch" ]]
sudo grep -Fx "VERSION_CODENAME=$codename" "$root/etc/os-release"
packages=(cockpit)
if [[ "$wifi_client" == 1 ]]; then packages+=(iw wpasupplicant); fi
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
sudo timeout 240s chroot "$root" /usr/bin/apt-get install -y --no-remove --no-install-recommends --download-only "${packages[@]}"
sudo timeout 240s unshare --net chroot "$root" /usr/bin/env DEBIAN_FRONTEND=noninteractive \
  /usr/bin/apt-get install -y --no-remove --no-install-recommends --no-download "${packages[@]}"
sudo chroot "$root" /usr/bin/apt-get clean
sudo rm -- "$root/usr/sbin/policy-rc.d" "$root/etc/resolv.conf"
if sudo test -e "$root/etc/resolv.conf.simpleoffice-build" || sudo test -L "$root/etc/resolv.conf.simpleoffice-build"; then
  sudo mv -- "$root/etc/resolv.conf.simpleoffice-build" "$root/etc/resolv.conf"
fi
# No package is allowed to start here. Keep the web administration socket
# masked across normal boots and systemd presets until explicitly unmasked.
mask_unit() {
  local unit="$root/etc/systemd/system/$1"
  if [[ "$(sudo readlink -- "$unit" || true)" != /dev/null ]]; then
    sudo ln -s -- /dev/null "$unit"
  fi
  sudo test "$(sudo readlink -- "$unit")" = /dev/null
}
sudo install -d -m 0755 "$root/etc/systemd/system"
mask_unit cockpit.socket
sudo test -f "$root/usr/lib/systemd/system/cockpit.socket"
socket_state="$(sudo systemctl --root="$root" is-enabled cockpit.socket || true)"
[[ "$socket_state" == masked ]]
sudo timeout 20s unshare --net chroot "$root" /usr/bin/cockpit-bridge --version
if [[ "$wifi_client" == 1 ]]; then
  # The WLAN add-on stays available without auto-associating.
  mask_unit wpa_supplicant.service
  sudo timeout 20s unshare --net chroot "$root" /usr/sbin/iw --version
  sudo timeout 20s unshare --net chroot "$root" /usr/sbin/wpa_supplicant -v
fi

#!/usr/bin/env bash
# Called only by the native builder, on its newly mounted Debian partition.
set -euo pipefail
root="$(realpath -e -- "${1:?missing new mounted image root}")"
[[ "$root" =~ ^/tmp/simpleoffice-zero2w\.[a-zA-Z0-9]+/root$ ]]
mountpoint -q -- "$root"
[[ "$(findmnt -rnco SOURCE --target "$root")" =~ ^/dev/loop[0-9]+p[0-9]+$ ]]
profile="${2:?missing Debian image profile}"
wifi_client="${3:?missing WLAN client flag}"
csi_camera="${4:-0}"
case "$profile:$wifi_client:$csi_camera" in
  trixie-arm64:0:0|trixie-arm64:1:0|trixie-arm64:1:1) codename=trixie; arch=aarch64 ;;
  forky-arm64-preview:0:0) codename=forky; arch=aarch64 ;;
  trixie-amd64-test:0:0) codename=trixie; arch=x86_64 ;;
  *) exit 2 ;;
esac
[[ "$(uname -m)" == "$arch" ]]
sudo grep -Fx "VERSION_CODENAME=$codename" "$root/etc/os-release"
packages=(cockpit libglib2.0-bin)
if [[ "$wifi_client" == 1 ]]; then packages+=(iw wpasupplicant); fi
if [[ "$csi_camera" == 1 ]]; then
  packages+=(libcamera-tools libcamera-ipa gstreamer1.0-tools gstreamer1.0-libcamera
             gstreamer1.0-plugins-base gstreamer1.0-plugins-good)
fi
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
sudo test -x "$root/usr/bin/gdbus"
sudo timeout 20s unshare --net chroot "$root" /usr/bin/cockpit-bridge --version
if [[ "$wifi_client" == 1 ]]; then
  # The WLAN add-on stays available without auto-associating.
  mask_unit wpa_supplicant.service
  sudo timeout 20s unshare --net chroot "$root" /usr/sbin/iw --version
  sudo timeout 20s unshare --net chroot "$root" /usr/sbin/wpa_supplicant -v
fi
if [[ "$csi_camera" == 1 ]]; then
  # The mounted image must itself load the camera plugin and encode a
  # synthetic frame unprivileged, offline, with no camera opened.
  guest=(sudo timeout 35s unshare --net chroot --userspec=65534:65534 "$root"
         /usr/bin/env HOME=/tmp GST_REGISTRY=/tmp/simpleoffice-gst-build-registry.bin)
  sudo test ! -e "$root/tmp/simpleoffice-gst-build-registry.bin"
  sudo test ! -L "$root/tmp/simpleoffice-gst-build-registry.bin"
  sudo test -x "$root/usr/bin/cam"
  "${guest[@]}" /usr/bin/gst-inspect-1.0 libcamerasrc >/dev/null
  "${guest[@]}" /usr/bin/gst-launch-1.0 -q videotestsrc num-buffers=1 ! queue max-size-buffers=1 \
    ! video/x-raw,format=NV12,colorimetry=bt709,width=640,height=480,framerate=15/1 \
    ! videoconvert ! jpegenc snapshot=true quality=75 ! fdsink fd=1 sync=false | python3 -I -c \
    'import sys; p=sys.stdin.buffer.read(384*1024+1); assert 4<len(p)<=384*1024 and p.startswith(bytes.fromhex("ffd8")) and p.endswith(bytes.fromhex("ffd9")); print("scanstation_csi_image_gstreamer_fixture=pass")'
  sudo rm -f -- "$root/tmp/simpleoffice-gst-build-registry.bin"
fi

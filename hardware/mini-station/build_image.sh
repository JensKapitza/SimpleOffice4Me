#!/usr/bin/env bash
# Only modifies a new regular image file mounted on its own loop device.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "$here/unmount_image.sh"
profile="${1:?Use trixie-arm64, forky-arm64-preview or trixie-amd64-test}"
out="${2:?Provide a new staging/output directory}"
plan_source=""
wifi_client=0
csi_camera=0
if [[ $# -eq 4 && "$3" == "--plan" && -n "$4" ]]; then
  plan_source="$4"
elif [[ $# -eq 3 && "$3" == "--wifi-client" ]]; then
  wifi_client=1
elif [[ $# -eq 3 && "$3" == "--csi-camera" ]]; then
  wifi_client=1
  csi_camera=1
elif [[ $# -ne 2 ]]; then
  echo 'Usage: build_image.sh PROFILE NEW_OUTPUT_DIRECTORY [--plan LOCAL_PLAN_JSON | --wifi-client | --csi-camera]' >&2
  exit 2
fi
if [[ $wifi_client == 1 && "$profile" != trixie-arm64 ]]; then
  echo '--wifi-client and --csi-camera require the Trixie ARM64 profile' >&2
  exit 2
fi
model=""
case "$profile" in
  trixie-arm64)
    os_path='trixie/daily/latest/debian-13-raspi-arm64-daily'
    arch=aarch64
    model='Raspberry Pi Zero 2 W Rev 1.0'
    ;;
  forky-arm64-preview)
    os_path='forky/daily/latest/debian-14-raspi-arm64-daily'
    arch=aarch64
    model='Raspberry Pi 5 Model B Rev 1.0'
    ;;
  trixie-amd64-test)
    os_path='trixie/daily/latest/debian-13-generic-amd64-daily'
    arch=x86_64
    ;;
  *) echo 'Unsupported native Debian image profile' >&2; exit 2 ;;
esac
if [[ "$(uname -m)" != "$arch" ]]; then
  printf 'Building this profile requires a native %s builder\n' "$arch" >&2
  exit 2
fi
readonly profile os_path model arch
readonly base_origin='https://cloud.debian.org/images/cloud/'
if [[ -n "$plan_source" ]]; then
  readonly image_name="simpleoffice-ministation-$profile-configured.img.xz"
elif [[ $csi_camera == 1 ]]; then
  readonly image_name="simpleoffice-ministation-$profile-csi-camera.img.xz"
elif [[ $wifi_client == 1 ]]; then
  readonly image_name="simpleoffice-ministation-$profile-wifi-client.img.xz"
else
  readonly image_name="simpleoffice-ministation-$profile.img.xz"
fi
[[ ! -e "$out" && ! -L "$out" ]]
out="$(realpath -- "$out")"
guest_python=(/usr/bin/python3 -I)
if [[ "$arch" == aarch64 ]]; then
  qemu="$(command -v qemu-aarch64-static)"
  guest_python=(/tmp/simpleoffice-qemu "${guest_python[@]}")
fi
work="$(mktemp -d -- /tmp/simpleoffice-zero2w.XXXXXXXX)"
loop=""
cleanup() {
  local rc=$?
  if mountpoint -q "$work/boot"; then unmount_image_mount "$work/boot" || return 1; fi
  if mountpoint -q "$work/root"; then unmount_image_mount "$work/root" || return 1; fi
  if [[ -n "$loop" ]]; then sudo losetup -d "$loop" || return 1; fi
  rm -rf -- "$work"
  return "$rc"
}
trap cleanup EXIT
mkdir "$work/boot" "$work/root"
if [[ -n "$plan_source" ]]; then
  # Parse as the invoking user before downloads or privileged work.
  python3 "$here/stage_plan.py" "$plan_source" "$work/selected-plan.json"
fi

fetch() {
  curl --fail --location --proto '=https' --proto-redir '=https' --silent --show-error \
    --retry 2 --connect-timeout 20 --max-time 600 --max-filesize "$3" --output "$2" "$1"
}
fetch "${base_origin}${os_path%/*}/SHA512SUMS" "$work/upstream.SHA512SUMS" 65536
fetch "${base_origin}${os_path}.json" "$work/base.json" 2000000
fetch "${base_origin}${os_path}.tar.xz" "$work/base.tar.xz" 2500000000
base_sha="$(python3 "$here/debian_source.py" "$work/base.tar.xz" "$work/upstream.SHA512SUMS" "${os_path##*/}.tar.xz" "$work/board.img")"
rm -- "$work/base.tar.xz"
printf 'Verified Debian Cloud base SHA-512: %s\n' "$base_sha"
[[ -f "$work/board.img" && ! -L "$work/board.img" ]]
loop="$(sudo losetup --find --show --partscan --nooverlap -- "$work/board.img")"
[[ "$loop" =~ ^/dev/loop[0-9]+$ ]]
boot_partition=""
root_partition=""
for _ in {1..30}; do
  if [[ -b "${loop}p1" ]]; then
    mapfile -t partitions < <(lsblk -rpn --output PATH,TYPE "$loop" | awk '$2=="part"{print $1}')
    for part in "${partitions[@]}"; do
      [[ "$part" =~ ^"${loop}"p[0-9]+$ && -b "$part" ]]
      format="$(sudo blkid -p -o value -s TYPE "$part" || true)"
      case "$format" in
        vfat) if [[ "$boot_partition" != "$part" ]]; then [[ -z "$boot_partition" ]]; boot_partition="$part"; fi ;;
        ext4) if [[ "$root_partition" != "$part" ]]; then [[ -z "$root_partition" ]]; root_partition="$part"; fi ;;
      esac
    done
  fi
  if [[ -n "$boot_partition" && -n "$root_partition" ]]; then break; fi
  sleep 1
done
[[ -n "$boot_partition" && -n "$root_partition" ]]
sudo mount -o ro,nosuid,nodev,noexec -- "$boot_partition" "$work/boot"
if [[ "$arch" == aarch64 ]]; then
  test -f "$work/boot/config.txt"
else
  test -n "$(sudo find "$work/boot" -maxdepth 3 -type f -iname bootx64.efi -print -quit)"
fi
unmount_image_mount "$work/boot"
sudo mount -o rw,nosuid,nodev -- "$root_partition" "$work/root"
test -f "$work/root/etc/debian_version" -a -x "$work/root/usr/bin/python3"

bash "$here/add_image_packages.sh" "$work/root" "$profile" "$wifi_client" "$csi_camera"
if [[ $wifi_client == 1 ]]; then
  sudo install -D -m 0644 "$here/prepare_wifi_client.py" \
    "$work/root/usr/lib/simpleoffice-scanstation/prepare_wifi_client.py"
  # Validate the installed CLI in the actual native image, with no network.
  sudo timeout 20s unshare --net chroot "$work/root" /usr/bin/python3 -I \
    /usr/lib/simpleoffice-scanstation/prepare_wifi_client.py /tmp/simpleoffice-test.network --dhcp-interface wlan0
  sudo grep -Fx 'UseGateway=no' "$work/root/tmp/simpleoffice-test.network"
  sudo grep -Fx 'Name=wlan0' "$work/root/tmp/simpleoffice-test.network"
  sudo rm -- "$work/root/tmp/simpleoffice-test.network"
fi

python3 "$here/stage_overlay.py" "$work/overlay" --image-profile "$profile"
sudo install -D -m 0644 "$work/overlay/usr/share/simpleoffice-scanstation/image-profile" \
  "$work/root/usr/share/simpleoffice-scanstation/image-profile"
sudo install -D -m 0644 "$work/overlay/usr/lib/simpleoffice-scanstation/station_health.py" \
  "$work/root/usr/lib/simpleoffice-scanstation/station_health.py"
sudo install -D -m 0644 "$work/overlay/usr/lib/simpleoffice-scanstation/wifi_capabilities.py" \
  "$work/root/usr/lib/simpleoffice-scanstation/wifi_capabilities.py"
for unit in simpleoffice-scanstation-health.service simpleoffice-scanstation-network.service simpleoffice-scanstation-network.timer; do
  sudo install -D -m 0644 "$work/overlay/usr/lib/systemd/system/$unit" "$work/root/usr/lib/systemd/system/$unit"
done
sudo install -D -m 0644 "$work/overlay/simpleoffice-scanstation.manifest.json" \
  "$work/root/usr/share/simpleoffice-scanstation/overlay-manifest.json"
# Ship the visual theme as an inactive option: no initramfs, kernel or default-theme edits.
theme=usr/share/plymouth/themes/simpleoffice-forky
for file in forky-boot.png simpleoffice-forky.plymouth simpleoffice-forky.script; do
  sudo install -D -m 0644 "$work/overlay/$theme/$file" "$work/root/$theme/$file"
done
sudo mkdir -p "$work/root/etc/systemd/system/multi-user.target.wants"
sudo ln -s -- /usr/lib/systemd/system/simpleoffice-scanstation-health.service \
  "$work/root/etc/systemd/system/multi-user.target.wants/simpleoffice-scanstation-health.service"
sudo mkdir -p "$work/root/etc/systemd/system/timers.target.wants"
sudo ln -s -- /usr/lib/systemd/system/simpleoffice-scanstation-network.timer \
  "$work/root/etc/systemd/system/timers.target.wants/simpleoffice-scanstation-network.timer"

# Execute the actual guest Python binary from the image, not host Python.
# Test the same default plan path and installation used by a configured build.
station_plan="$work/root/etc/simpleoffice-scanstation/plan.json"
install_plan() {
  sudo test ! -e "$station_plan"
  sudo test ! -L "$station_plan"
  sudo install -D -m 0644 -- "$1" "$station_plan"
}
if [[ "$arch" == aarch64 ]]; then
  sudo install -m 0755 "$qemu" "$work/root/tmp/simpleoffice-qemu"
fi
printf '%s\0' "$model" | sudo tee "$work/root/tmp/simpleoffice-model" >/dev/null
smoke() {
  sudo timeout 30s chroot "$work/root" "${guest_python[@]}" \
    /usr/lib/simpleoffice-scanstation/station_health.py \
    --model-path /tmp/simpleoffice-model --status /tmp/simpleoffice-health.json
  sudo cat "$work/root/tmp/simpleoffice-health.json" | python3 -c \
    'import json,sys;r=json.load(sys.stdin);assert r["arch"]==sys.argv[4] and r["hardware"]!="unverified" and r["state"]=="unpaired" and r["network_join"]=="not_requested" and r["setup_plan"]==sys.argv[1];assert r["image_profile"]==sys.argv[2] and r["image_model_match"]==sys.argv[3];assert ("station_id" in r and "scanner_requested" in r) == (sys.argv[1]=="valid");print("scanstation_image_plan="+sys.argv[1])' "$1" "$profile" "${2:-target}" "$arch"
}
smoke not_provided
printf 'Raspberry Pi Zero W Rev 1.1\0' | sudo tee "$work/root/tmp/simpleoffice-model" >/dev/null
smoke not_provided different
printf '%s\0' "$model" | sudo tee "$work/root/tmp/simpleoffice-model" >/dev/null
printf '%s\n' '{"schema":1,"station_id":"ci-station","scanner":"usb-hid"}' > "$work/fixture.json"
python3 "$here/stage_plan.py" "$work/fixture.json" "$work/fixture-staged.json"
install_plan "$work/fixture-staged.json"
smoke valid
sudo cat "$work/root/tmp/simpleoffice-health.json" | python3 -c \
  'import json,sys;r=json.load(sys.stdin);assert r["station_id"]=="ci-station" and r["scanner_requested"]=="usb-hid"'
printf '%s\n' '{"schema":1,"station_id":"ci-station","scanner":"usb-hid","password":"synthetic"}' \
  | sudo tee "$station_plan" >/dev/null
smoke invalid
sudo rm -- "$station_plan"
smoke not_provided
if [[ -n "$plan_source" ]]; then
  install_plan "$work/selected-plan.json"
  smoke valid
fi
# Report generation in an isolated network namespace: no host addresses,
# association, external server or pairing is part of the image build.
sudo timeout 30s unshare --net chroot "$work/root" "${guest_python[@]}" \
  /usr/lib/simpleoffice-scanstation/station_health.py --network-report /tmp/simpleoffice-network.json
sudo cat "$work/root/tmp/simpleoffice-network.json" | python3 -c \
  'import json,sys;r=json.load(sys.stdin);assert set(r)=={"network_probe","pairing","wifi","ethernet"};assert r["pairing"]=="not_implemented";expected={"link":"not_detected",**dict.fromkeys(("ip","ipv4","ipv6"),"none_observed")} if r["network_probe"]=="observed" else dict.fromkeys(("link","ip","ipv4","ipv6"),"unknown");assert r["network_probe"] in {"observed","unavailable"} and r["wifi"]==r["ethernet"]==expected'
sudo test "$(sudo stat -c '%a' "$work/root/tmp/simpleoffice-network.json")" = 600
sudo rm -- "$work/root/tmp/simpleoffice-network.json"
bash "$here/check_image_event_storage.sh" "$work/root" "$arch"
printf 'scanstation_image_userspace=pass; arch=%s\n' "$arch"
sudo test -f "$work/root/var/lib/dpkg/status"
sudo test ! -L "$work/root/var/lib/dpkg/status"
sudo cat -- "$work/root/var/lib/dpkg/status" | python3 -I "$here/image_wifi_packages.py" > "$work/wifi-packages.json"
printf 'scanstation_image_wifi_packages='
cat -- "$work/wifi-packages.json"
socket_mask="$(sudo readlink -- "$work/root/etc/systemd/system/cockpit.socket")"
sudo cat -- "$work/root/var/lib/dpkg/status" | python3 -I "$here/image_wifi_packages.py" \
  --cockpit-socket-mask "$socket_mask" > "$work/cockpit-packages.json"
printf 'scanstation_image_cockpit_packages='
cat -- "$work/cockpit-packages.json"
if [[ $csi_camera == 1 ]]; then
  sudo cat -- "$work/root/var/lib/dpkg/status" | python3 -I "$here/image_wifi_packages.py" \
    --csi-camera > "$work/camera-packages.json"
  printf 'scanstation_image_csi_packages='
  cat -- "$work/camera-packages.json"
fi
if [[ "$arch" == aarch64 ]]; then sudo rm -- "$work/root/tmp/simpleoffice-qemu"; fi
sudo rm -- "$work/root/tmp/simpleoffice-model" "$work/root/tmp/simpleoffice-health.json"
unmount_image_mount "$work/root"
sudo losetup -d "$loop"
loop=""

# Keep the source pointer and installed distribution notices. The file is not a published release.
printf 'Debian Cloud base: %s.tar.xz\nBase SHA-512: %s\nOriginal metadata: debian-base.json and upstream.SHA512SUMS\nOriginal package notices remain in /usr/share/doc.\nValidation at build stage: user-space only; see separate CI boot checks.\n' \
  "${base_origin}${os_path}" "$base_sha" > "$work/upstream.txt"
xz -T2 -4 --stdout -- "$work/board.img" > "$work/$image_name"
(
  cd "$work"
  sha256sum -- "$image_name" wifi-packages.json cockpit-packages.json > SHA256SUMS
  if [[ $csi_camera == 1 ]]; then sha256sum -- camera-packages.json >> SHA256SUMS; fi
  xz --test -- "$image_name"
)
mkdir -- "$out"
mv -- "$work/base.json" "$out/debian-base.json"
mv -- "$work/upstream.txt" "$work/upstream.SHA512SUMS" "$work/SHA256SUMS" \
  "$work/wifi-packages.json" "$work/cockpit-packages.json" "$work/$image_name" "$out/"
if [[ $csi_camera == 1 ]]; then mv -- "$work/camera-packages.json" "$out/"; fi

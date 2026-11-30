#!/usr/bin/env bash
# Only modifies a new regular image file mounted on its own loop device.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
profile="${1:?Use trixie-arm64 or forky-arm64-preview}"
out="${2:?Provide a new staging/output directory}"
[[ $# -eq 2 ]]
case "$profile" in
  trixie-arm64)
    os_path='trixie/daily/latest/debian-13-raspi-arm64-daily'
    ;;
  forky-arm64-preview)
    os_path='forky/daily/latest/debian-14-raspi-arm64-daily'
    ;;
  *) echo 'Unsupported native Debian Pi image profile' >&2; exit 2 ;;
esac
readonly profile os_path
readonly base_origin='https://cloud.debian.org/images/cloud/'
readonly image_name="simpleoffice-ministation-$profile.img.xz"
[[ ! -e "$out" && ! -L "$out" ]]
out="$(realpath -- "$out")"
qemu="$(command -v qemu-aarch64-static)"
model='Raspberry Pi Zero 2 W Rev 1.0'
work="$(mktemp -d -t simpleoffice-zero2w.XXXXXXXX)"
loop=""
cleanup() {
  local rc=$?
  if mountpoint -q "$work/boot"; then sudo umount -- "$work/boot" || return 1; fi
  if mountpoint -q "$work/root"; then sudo umount -- "$work/root" || return 1; fi
  if [[ -n "$loop" ]]; then sudo losetup -d "$loop" || return 1; fi
  rm -rf -- "$work"
  return "$rc"
}
trap cleanup EXIT
mkdir "$work/boot" "$work/root"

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
test -f "$work/boot/config.txt"
sudo umount -- "$work/boot"
sudo mount -o rw,nosuid,nodev -- "$root_partition" "$work/root"
test -f "$work/root/etc/debian_version" -a -x "$work/root/usr/bin/python3"

python3 "$here/stage_overlay.py" "$work/overlay"
sudo install -D -m 0644 "$work/overlay/usr/lib/simpleoffice-scanstation/station_health.py" \
  "$work/root/usr/lib/simpleoffice-scanstation/station_health.py"
sudo install -D -m 0644 "$work/overlay/usr/lib/systemd/system/simpleoffice-scanstation-health.service" \
  "$work/root/usr/lib/systemd/system/simpleoffice-scanstation-health.service"
sudo install -D -m 0644 "$work/overlay/simpleoffice-scanstation.manifest.json" \
  "$work/root/usr/share/simpleoffice-scanstation/overlay-manifest.json"
sudo mkdir -p "$work/root/etc/systemd/system/multi-user.target.wants"
sudo ln -s -- /usr/lib/systemd/system/simpleoffice-scanstation-health.service \
  "$work/root/etc/systemd/system/multi-user.target.wants/simpleoffice-scanstation-health.service"

# Execute the actual ARM userland binary inside the image, not host Python.
# Temporary QA files are removed before packaging; no plan is baked in.
sudo install -m 0755 "$qemu" "$work/root/tmp/simpleoffice-qemu"
printf '%s\0' "$model" | sudo tee "$work/root/tmp/simpleoffice-model" >/dev/null
smoke() {
  sudo timeout 30s chroot "$work/root" /tmp/simpleoffice-qemu /usr/bin/python3 -I \
    /usr/lib/simpleoffice-scanstation/station_health.py \
    --model-path /tmp/simpleoffice-model --plan /tmp/simpleoffice-plan.json \
    --status /tmp/simpleoffice-health.json
  sudo cat "$work/root/tmp/simpleoffice-health.json" | python3 -c \
    'import json,sys;r=json.load(sys.stdin);assert r["arch"]=="aarch64" and r["hardware"]!="unverified" and r["state"]=="unpaired" and r["network_join"]=="not_requested" and r["setup_plan"]==sys.argv[1];assert (r.get("scanner_requested")=="usb-hid" and r.get("station_id")=="ci-station") if sys.argv[1]=="valid" else ("station_id" not in r and "scanner_requested" not in r); print("scanstation_arm_plan="+sys.argv[1])' "$1"
}
smoke not_provided
printf '%s\n' '{"schema":1,"station_id":"ci-station","scanner":"usb-hid"}' \
  | sudo tee "$work/root/tmp/simpleoffice-plan.json" >/dev/null
smoke valid
printf '%s\n' '{"schema":1,"station_id":"ci-station","scanner":"usb-hid","password":"synthetic"}' \
  | sudo tee "$work/root/tmp/simpleoffice-plan.json" >/dev/null
smoke invalid
echo "scanstation_arm_userspace=pass"
sudo rm -- "$work/root/tmp/simpleoffice-qemu" "$work/root/tmp/simpleoffice-model" \
  "$work/root/tmp/simpleoffice-health.json" "$work/root/tmp/simpleoffice-plan.json"
sudo umount -- "$work/root"
sudo losetup -d "$loop"
loop=""

# Keep the source pointer and installed distribution notices. The file is not a published release.
printf 'Debian Cloud base: %s.tar.xz\nBase SHA-512: %s\nOriginal metadata: debian-base.json and upstream.SHA512SUMS\nOriginal package notices remain in /usr/share/doc.\nValidation: ARM user-space only; no hardware or kernel boot.\n' \
  "${base_origin}${os_path}" "$base_sha" > "$work/upstream.txt"
xz -T2 -4 --stdout -- "$work/board.img" > "$work/$image_name"
(
  cd "$work"
  sha256sum -- "$image_name" > SHA256SUMS
  xz --test -- "$image_name"
)
mkdir -- "$out"
mv -- "$work/base.json" "$out/debian-base.json"
mv -- "$work/upstream.txt" "$work/upstream.SHA512SUMS" "$work/SHA256SUMS" "$work/$image_name" "$out/"

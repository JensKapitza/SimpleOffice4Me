#!/usr/bin/env bash
# Called only by build_image.sh on its freshly built and mounted image.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
root="${1:?pass the mounted image root}"
arch="${2:?pass aarch64 or x86_64}"
runner=()
case "$arch" in
  aarch64) runner=(/tmp/simpleoffice-qemu) ;;
  x86_64) ;;
  *) exit 2 ;;
esac
[[ "$(findmnt -rn -o FSTYPE --mountpoint "$root")" == ext4 ]]
test_root="$(sudo mktemp -d -- "$root/tmp/simpleoffice-outbox.XXXXXXXX")"
[[ "$test_root" == "$root/tmp/simpleoffice-outbox."* ]]
trap 'sudo rm -rf -- "$test_root"' EXIT
guest_root="${test_root#"$root"}"
sudo chmod 0755 "$test_root"
sudo install -d -m 0700 -o 65534 -g 65534 "$test_root/state"
for name in device_event_codec.py debian_event_storage.py check_image_event_storage.py; do
  sudo install -m 0644 "$here/$name" "$test_root/$name"
done
for phase in write ack next; do
  result="$(sudo timeout 30s unshare --net chroot --userspec=65534:65534 --groups=65534 -- "$root" \
      "${runner[@]}" /usr/bin/python3 -E -s -B "$guest_root/check_image_event_storage.py" "$guest_root/state" "$phase" "$arch")"
  [[ "$result" == "scanstation_image_outbox_phase=$phase; arch=$arch" ]]
  printf '%s\n' "$result"
done
sudo rm -rf -- "$test_root"
trap - EXIT
sudo test ! -e "$test_root"
printf '%s\n' "scanstation_image_outbox_ext4=pass; arch=$arch; uid=65534; boot=no"

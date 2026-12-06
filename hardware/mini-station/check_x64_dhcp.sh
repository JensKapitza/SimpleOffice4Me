#!/usr/bin/env bash
# A restricted, emulated Ethernet with an internal DHCP server. No host routing,
# listening port, account, real interface, Internet, or persistent image write.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
image="$(realpath -e -- "${1:?pass the compressed x64 test image}")"
[[ $# -eq 1 && -f "$image" && "$(basename -- "$image")" == simpleoffice-ministation-trixie-amd64-test.img.xz ]]
work="$(mktemp -d)"
vm=""
cleanup() {
  if [[ -n "$vm" ]]; then
    kill "$vm" 2>/dev/null || true
    wait "$vm" 2>/dev/null || true
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
umask 077
xz --decompress --stdout -- "$image" > "$work/disk.raw"
cp -- /usr/share/OVMF/OVMF_VARS_4M.fd "$work/vars.fd"
printf '%s\n' 'instance-id: simpleoffice-ci-dhcp' 'local-hostname: simpleoffice-ci-dhcp' > "$work/meta-data"
python3 - "$here/check_x64_dhcp_guest.py" "$work/user-data" <<'PY'
import json
from pathlib import Path
import sys
probe = "/run/simpleoffice-ci-dhcp.py"
config = {"users": [], "disable_root": True, "ssh_pwauth": False,
          "write_files": [{"path": probe, "owner": "root:root", "permissions": "0600",
                           "content": Path(sys.argv[1]).read_text(encoding="ascii")}],
          "runcmd": [["/usr/bin/python3", "-I", probe]]}
Path(sys.argv[2]).write_text("#cloud-config\n" + json.dumps(config) + "\n", encoding="ascii")
PY
genisoimage -quiet -o "$work/seed.iso" -volid CIDATA -J -R "$work/user-data" "$work/meta-data"
timeout --kill-after=5s 240s qemu-system-x86_64 -machine q35 -accel tcg -m 1200 -smp 2 \
  -nodefaults -display none -monitor none -no-reboot \
  -netdev 'user,id=fixture,restrict=on,net=10.91.18.0/24,ipv6=off' \
  -device 'virtio-net-pci,netdev=fixture,mac=02:11:22:18:00:19' \
  -serial "file:$work/serial.log" -serial "file:$work/result.log" \
  -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
  -drive if=pflash,format=raw,file="$work/vars.fd" \
  -drive "file=$work/disk.raw,if=virtio,format=raw,snapshot=on" \
  -drive "file=$work/seed.iso,media=cdrom,format=raw,readonly=on" &
vm=$!
for _ in {1..230}; do
  if [[ -f "$work/result.log" ]]; then
    if grep -Fqx 'scanstation_x64_dhcp=pass' <(tr -d '\r' <"$work/result.log"); then
      echo 'scanstation_x64_dhcp=pass; interface=virtual_ethernet; report=redacted'
      exit 0
    fi
    if grep -q '^scanstation_x64_dhcp_error=' "$work/result.log"; then
      grep '^scanstation_x64_dhcp_error=' "$work/result.log" >&2
      exit 1
    fi
  fi
  kill -0 "$vm" 2>/dev/null || break
  sleep 1
done
echo 'The x64 UEFI guest did not report a DHCP result' >&2
exit 1

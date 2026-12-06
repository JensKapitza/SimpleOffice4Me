#!/usr/bin/env bash
# Run only on an isolated Linux test machine with Docker and ARM binfmt configured.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
qemu="$(realpath -e "$(command -v qemu-arm-static)")"
command -v qemu-system-arm >/dev/null
work="$(mktemp -d -t simpleoffice-armel.XXXXXXXX)"
image="simpleoffice-armel-smoke:${work##*.}"
built=false
container=''
cleanup() {
  local rc=$?
  if [[ -n "$container" ]]; then docker rm "$container" >/dev/null || rc=1; fi
  if "$built"; then docker image rm "$image" >/dev/null || rc=1; fi
  rm -f -- "$work/"{abi,zImage,qemu-zero.dtb,initramfs.cpio.gz,qemu.log,pl011.log,mini-uart.log}
  rmdir -- "$work"
  return "$rc"
}
trap cleanup EXIT
docker build --platform linux/arm/v5 --tag "$image" \
  --file "$here/Dockerfile.armel-smoke" "$here"
built=true
docker run --rm --platform linux/arm/v5 --network none --read-only \
  --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=8m \
  --mount "type=bind,source=$qemu,target=/simpleoffice-qemu,readonly" \
  --entrypoint /simpleoffice-qemu "$image" -cpu arm1176 \
  /usr/bin/python3 -B /opt/simpleoffice/test_armel_userspace.py

# Use ARM1176 for every child too. In-process plugin scanning avoids an
# implicit binfmt fallback to a newer virtual CPU for GStreamer's helper.
docker run --rm --platform linux/arm/v5 --network none --read-only \
  --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
  --mount "type=bind,source=$qemu,target=/simpleoffice-qemu,readonly" \
  --entrypoint /simpleoffice-qemu "$image" -cpu arm1176 \
  /usr/bin/python3 -B /opt/simpleoffice/check_armel_local_io.py

# Copy only the staged test inputs, not the container root or vendor firmware.
container="$(docker create --platform linux/arm/v5 --network none "$image")"
docker cp "$container:/opt/simpleoffice-kernel/." "$work"
abi="$(cat "$work/abi")"
[[ "$abi" =~ ^[0-9][0-9a-z.+~-]*-rpi$ ]]
marker="simpleoffice_raspi0_pid1=pass; arch=armv6l; release=$abi; model=Raspberry Pi Zero; pm=qemu-disabled"
if timeout --kill-after=5s 90s qemu-system-arm -M raspi0 -display none -monitor none \
  -serial "file:$work/pl011.log" -serial "file:$work/mini-uart.log" -nic none -no-reboot \
  -kernel "$work/zImage" -dtb "$work/qemu-zero.dtb" -initrd "$work/initramfs.cpio.gz" \
  -append 'earlycon=pl011,mmio32,0x20201000,115200 console=ttyS0,115200 console=ttyAMA0,115200 rdinit=/init loglevel=8' \
  >"$work/qemu.log" 2>&1; then
  rc=0
else
  rc=$?
fi
for log in pl011.log mini-uart.log qemu.log; do
  printf '\n--- %s ---\n' "$log"
  if [[ -f "$work/$log" ]]; then tail -n 80 "$work/$log"; fi
done
# The guest deliberately idles after the marker: reset is not part of this test.
# Require the full guest marker and reject crashes or panics even on timeout.
[[ "$rc" == 0 || "$rc" == 124 ]]
found=false
station=false
micropython=false
codec=false
reopen=false
for log in pl011.log mini-uart.log; do
  if [[ ! -f "$work/$log" ]]; then continue; fi
  if grep -Fiq 'Kernel panic' "$work/$log"; then exit 1; fi
  if grep -Fx "$marker" < <(tr -d '\r' <"$work/$log"); then found=true; fi
  if grep -Fx 'simpleoffice_raspi0_station_health=pass; uid=65534; network_join=not_requested' \
    < <(tr -d '\r' <"$work/$log"); then station=true; fi
  if grep -Fx 'simpleoffice_raspi0_micropython=pass; runtime=unix; uid=65534' \
    < <(tr -d '\r' <"$work/$log"); then micropython=true; fi
  if grep -Fx 'simpleoffice_raspi0_device_codec=pass; runtime=micropython' \
    < <(tr -d '\r' <"$work/$log"); then codec=true; fi
  if grep -Fx 'simpleoffice_raspi0_guest_file_reopen=pass; medium=ram' \
    < <(tr -d '\r' <"$work/$log"); then reopen=true; fi
done
"$found" && "$station" && "$micropython" && "$codec" && "$reopen"

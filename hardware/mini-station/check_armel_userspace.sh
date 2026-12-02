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
  rm -f -- "$work/"{abi,zImage,zero.dtb,initramfs.cpio.gz,serial.log}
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

# Copy only the staged test inputs, not the container root or vendor firmware.
container="$(docker create --platform linux/arm/v5 --network none "$image")"
docker cp "$container:/opt/simpleoffice-kernel/." "$work"
abi="$(cat "$work/abi")"
[[ "$abi" =~ ^[0-9][0-9a-z.+~-]*-rpi$ ]]
marker="simpleoffice_raspi0_pid1=pass; arch=armv6l; release=$abi; model=Raspberry Pi Zero"
if timeout --kill-after=5s 90s qemu-system-arm -M raspi0 -display none -monitor none \
  -serial stdio -serial null -nic none -no-reboot \
  -kernel "$work/zImage" -dtb "$work/zero.dtb" -initrd "$work/initramfs.cpio.gz" \
  -append 'console=ttyAMA0,115200 rdinit=/init quiet' >"$work/serial.log" 2>&1; then
  rc=0
else
  rc=$?
fi
tail -n 60 "$work/serial.log"
# The guest reboot may not exit on this model. A full guest marker is required
# even on timeout; reject QEMU errors and guest panics regardless of the marker.
[[ "$rc" == 0 || "$rc" == 124 ]]
grep -Fx "$marker" < <(tr -d '\r' <"$work/serial.log")
if grep -Fiq 'Kernel panic' "$work/serial.log"; then exit 1; fi

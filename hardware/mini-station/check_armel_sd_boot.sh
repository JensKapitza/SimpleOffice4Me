#!/usr/bin/env bash
# QEMU boots the real SD filesystem and Debian PID 1; the GPU loader is not emulated.
set -euo pipefail
disk="${1:?expected a private regular SD image}"
firmware="${2:?expected the packaged files staged for the FAT volume}"
disk_id="${3:?expected the disk PARTUUID prefix}"
[[ $# -eq 3 && -f "$disk" && ! -L "$disk" && "$disk_id" =~ ^[0-9a-f]{8}$ ]]
[[ "$(stat -c %s -- "$disk")" == 2147483648 ]]
work="$(mktemp -d -t simpleoffice-zero-boot.XXXXXXXX)"
trap 'rm -rf -- "$work"' EXIT
umask 077

# Extract the exact boot payload from the candidate's FAT partition, not a
# separate fixture. Mounting the image on the runner is unnecessary.
offset=$((2048 * 512))
cmdline="$(mtype -i "$disk@@$offset" ::cmdline.txt)"
[[ "$cmdline" != *$'\n'* && " $cmdline " == *" root=PARTUUID=$disk_id-02 "* ]]
cfg="$work/config.txt"
mcopy -i "$disk@@$offset" ::config.txt "$cfg"
kernel="$(sed -n 's/^kernel=//p' "$cfg")"
[[ "$kernel" =~ ^vmlinuz-[0-9][0-9a-z.+~-]*-rpi$ ]]
initrd="initrd.img-${kernel#vmlinuz-}"
awk -v initrd="$initrd" '$1=="initramfs" && $2==initrd {ok=1} END{exit !ok}' "$cfg"
for file in "$kernel" "$initrd" bcm2835-rpi-zero.dtb; do
  mcopy -i "$disk@@$offset" "::$file" "$work/"
  cmp "$firmware/$file" "$work/$file"
done
cp "$work/bcm2835-rpi-zero.dtb" "$work/qemu-zero.dtb"
pm=/soc/watchdog@7e100000
compatible="$(fdtget -t s "$work/qemu-zero.dtb" "$pm" compatible)"
[[ " $compatible " == *" brcm,bcm2835-pm "* ]]
# The emulated raspi0 lacks this power-controller behavior. The DTB in
# FAT is unchanged. Nothing else is substituted for Debian's boot files.
fdtput -t s "$work/qemu-zero.dtb" "$pm" status disabled
[[ "$(fdtget -t s "$work/qemu-zero.dtb" "$pm" status)" == disabled ]]

# Mirror the known-good emulator setup without reserving real GPU/video
# CMA memory in the SD-controller test. Keep all other Debian arguments.
test_args=()
read -r -a disk_args <<<"$cmdline"
for arg in "${disk_args[@]}"; do
  if [[ "$arg" != cma=* ]]; then test_args+=("$arg"); fi
done
printf 'raspi0_test_only: cma=0; kernel/initramfs bytes: %s/%s\n' \
  "$(stat -c %s "$work/$kernel")" "$(stat -c %s "$work/$initrd")"
before="$(sha256sum -- "$disk")"
rc=0
timeout --kill-after=5s 160s qemu-system-arm -M raspi0 -display none -monitor none \
  -serial "file:$work/pl011.log" -serial "file:$work/mini-uart.log" -nic none -no-reboot \
  -drive "file=$disk,if=sd,format=raw,snapshot=on" \
  -kernel "$work/$kernel" -initrd "$work/$initrd" -dtb "$work/qemu-zero.dtb" \
  -append "${test_args[*]} cma=0 loglevel=8 initcall_debug earlycon=pl011,mmio32,0x20201000,115200 console=ttyAMA0,115200 systemd.show_status=1 systemd.log_target=console" \
  >"$work/qemu.log" 2>&1 || rc=$?
for log in pl011.log mini-uart.log qemu.log; do
  if [[ -f "$work/$log" ]]; then
    tail -n 100 "$work/$log"
    # Drop terminal line endings/escape sequences for positive/negative checks.
    tr -d '\r' <"$work/$log" | sed -E $'s/\033\\[[0-9;?]*[a-zA-Z]//g' >>"$work/consolidated.log"
  fi
done
[[ "$rc" == 0 || "$rc" == 124 ]]
[[ "$before" == "$(sha256sum -- "$disk")" ]]
if grep -Eiq 'Kernel panic|Failed to (mount /boot/firmware|start (simpleoffice-scanstation-health|SimpleOffice Scan Station local boot check))|You are in emergency mode' "$work/consolidated.log"; then
  echo 'Debian did not reach a clean boot' >&2
  exit 1
fi
grep -Eq 'mmcblk0:.*p1 p2' "$work/consolidated.log"
grep -Eiq 'Mounted (boot-firmware.mount|/boot/firmware)' "$work/consolidated.log"
grep -Eiq 'Finished (simpleoffice-scanstation-health.service|SimpleOffice Scan Station local boot check)' "$work/consolidated.log"
grep -Eiq 'Reached target (multi-user.target|Multi-User System)' "$work/consolidated.log"
printf 'trixie_armel_sd_system_boot=pass; medium=emulated_sd; debian_systemd=yes; native_dtb_unchanged=yes; gpu_loader_tested=no; hardware_tested=no\n'

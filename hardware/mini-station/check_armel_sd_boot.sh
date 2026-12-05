#!/usr/bin/env bash
# QEMU boots the real SD filesystem and Debian PID 1; the GPU loader is not emulated.
set -euo pipefail
disk="${1:?expected a private regular SD image}"
firmware="${2:?expected the packaged files staged for the FAT volume}"
disk_id="${3:?expected the disk PARTUUID prefix}"
seed="${4:-}"
[[ $# -ge 3 && $# -le 4 && -f "$disk" && ! -L "$disk" && "$disk_id" =~ ^[0-9a-f]{8}$ ]]
[[ "$(stat -c %s -- "$disk")" == 2147483648 ]]
extra=()
limit=160
if [[ -n "$seed" ]]; then
  [[ -f "$seed" && ! -L "$seed" && "$(stat -c %s -- "$seed")" == 16777216 ]]
  extra=(-drive "file=$seed,if=none,id=cidata,format=raw,readonly=on" -device usb-storage,drive=cidata)
  limit=260
fi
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

# Use the known-good ARM1176 RAM guest console configuration; keep the
# native firmware command line on the image intact.
printf 'raspi0_test_only: kernel/initramfs bytes: %s/%s\n' \
  "$(stat -c %s "$work/$kernel")" "$(stat -c %s "$work/$initrd")"
before="$(sha256sum -- "$disk")"
rc=0
timeout --kill-after=5s "${limit}s" qemu-system-arm -M raspi0 -display none -monitor none \
  -qmp "unix:$work/qmp,server=on,wait=off" \
  -serial "file:$work/pl011.log" -serial "file:$work/mini-uart.log" -nic none -no-reboot \
  -drive "file=$disk,if=sd,format=raw,snapshot=on" "${extra[@]}" \
  -kernel "$work/$kernel" -initrd "$work/$initrd" -dtb "$work/qemu-zero.dtb" \
  -append "earlycon=pl011,mmio32,0x20201000,115200 console=ttyS0,115200 console=ttyAMA0,115200 root=PARTUUID=$disk_id-02 rootfstype=ext4 rootwait ro loglevel=8 systemd.show_status=1 systemd.status_unit_format=name systemd.log_color=0 systemd.log_target=console systemd.journald.forward_to_console=1 systemd.journald.max_level_console=warning" \
  >"$work/qemu.log" 2>&1 &
emulator=$!
# Read-only diagnostic in a private local QMP socket. Sample only the
# emulated CPU's program counter to separate a true stall from lost UART.
python3 - "$work/qmp" <<'PY' >"$work/cpu.log" &
import json
import re
import socket
import sys
import time

for delay in (8, 12, 20):
    time.sleep(delay)
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(3)
            conn.connect(sys.argv[1])
            with conn.makefile("rb") as stream:
                if "QMP" not in json.loads(stream.readline()):
                    raise ValueError("unexpected QMP greeting")
                for name, args in (
                    ("qmp_capabilities", {}),
                    ("human-monitor-command", {"command-line": "info registers"}),
                ):
                    request = {"execute": name, "arguments": args, "id": name}
                    conn.sendall(json.dumps(request).encode() + b"\n")
                    for _ in range(10):
                        reply = json.loads(stream.readline())
                        if reply.get("id") == name:
                            break
                    else:
                        raise ValueError("missing QMP response")
                    if "return" not in reply:
                        raise ValueError("QMP command failed")
                pc = re.search(r"\bR15=([0-9a-f]+)", reply["return"], flags=re.I)
                print("raspi0_test_only: guest_pc=" + (pc.group(1) if pc else "unavailable"), flush=True)
    except (OSError, ValueError):
        print("raspi0_test_only: guest_pc=unavailable", flush=True)
PY
diagnostics=$!
wait "$emulator" || rc=$?
wait "$diagnostics"
cat "$work/cpu.log"
for log in pl011.log mini-uart.log qemu.log; do
  if [[ -f "$work/$log" ]]; then
    tail -n 100 "$work/$log"
    # Early failures and essential milestones may be above the output tail.
    grep -Ei 'mmcblk|EXT4-fs|boot-firmware|/boot/firmware|scanstation-health|Scan Station local|dbus.service|wpa_supplicant|networkmanager.service|permission denied|emergency' "$work/$log" | tail -n 40 || true
    # Drop terminal line endings/escape sequences for positive/negative checks.
    tr -d '\r' <"$work/$log" | sed -E $'s/\033\\[[0-9;?]*[a-zA-Z]//g' >>"$work/consolidated.log"
  fi
done
[[ "$rc" == 0 || "$rc" == 124 ]]
[[ "$before" == "$(sha256sum -- "$disk")" ]]
if grep -Eiq 'Kernel panic|Failed to (mount (boot-firmware[.]mount|/boot/firmware)|start (simpleoffice-scanstation-health|SimpleOffice Scan Station local boot check|dbus[.]service|wpa_supplicant[.]service|NetworkManager[.]service))|You are in emergency mode' "$work/consolidated.log"; then
  echo 'Debian did not reach a clean boot' >&2
  exit 1
fi
require_marker() {
  if ! grep -Eq -- "$1" "$work/consolidated.log"; then
    printf 'Missing SD boot evidence: %s\n' "$2" >&2
    exit 1
  fi
}
# Name-only status lines prevent systemd from shortening long unit names
# to fit the 80-column Raspberry Pi serial console.
require_marker 'mmcblk0:.*p1 p2' 'SD controller discovered the two partitions'
require_marker 'EXT4-fs [(]mmcblk0p2[)]: mounted filesystem' 'Debian mounted the SD root'
require_marker 'Mounted boot-firmware[.]mount([.]|$)' 'Debian mounted the FAT firmware volume'
require_marker 'Finished simpleoffice-scanstation-health[.]service([.]|$)' 'Station health service finished'
require_marker 'Started dbus[.]service([.]|$)' 'D-Bus started'
require_marker 'Started NetworkManager[.]service([.]|$)' 'NetworkManager started'
require_marker 'Reached target multi-user[.]target([.]|$)' 'Debian reached the multi-user target'
if [[ -n "$seed" ]]; then
  require_marker '^simpleoffice_armel_cidata_public_key_login=pass$' 'SSH public-key login over guest loopback'
  require_marker '^simpleoffice_armel_gpio_v2_import=pass$' 'libgpiod v2 via Debian system Python as an unprivileged user'
fi
printf 'trixie_armel_sd_system_boot=pass; medium=emulated_sd; debian_systemd=yes; native_dtb_unchanged=yes; gpu_loader_tested=no; hardware_tested=no\n'

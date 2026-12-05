#!/usr/bin/env bash
# Package-only gate inside the disposable Debian armel build container.
set -euo pipefail

check_payload() {
  local files="$1" abi="$2" board dtb compatible entry
  local dtbs="$files/usr/lib/linux-image-$abi"
  [[ -s "$files/boot/vmlinuz-$abi" ]]
  for board in b b-rev2 zero zero-w; do
    dtb="$dtbs/bcm2835-rpi-$board.dtb"
    [[ -s "$dtb" ]]
    compatible="$(fdtget -t s "$dtb" / compatible)"
    [[ " $compatible " == *" brcm,bcm2835 "* ]]
  done
  for entry in bootcode.bin start.elf fixup.dat; do
    [[ -s "$files/usr/lib/raspi-firmware/$entry" ]]
  done
  # These are built-in Linux USB classes, not out-of-tree DKMS claims.
  local module modules="$files/usr/lib/modules/$abi/kernel"
  for module in rtl8xxxu rt2800usb ath9k_htc uvcvideo; do
    [[ -n "$(find "$modules" -type f -name "$module.ko*" -print -quit)" ]]
    printf 'trixie_armel_usb_module=present; module=%s
' "$module"
  done
}

[[ $# -eq 0 && "$(dpkg --print-architecture)" == armel ]]
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
cd "$work"
# Keep the download sandbox active even though the Docker build runs as root.
chown _apt -- "$work"
apt-get download linux-image-rpi
meta=(linux-image-rpi_*.deb)
[[ ${#meta[@]} -eq 1 && -f "${meta[0]}" && "$(dpkg-deb -f "${meta[0]}" Architecture)" == armel ]]
dependency="$(dpkg-deb -f "${meta[0]}" Depends)"
pattern='^linux-image-([0-9][0-9a-z.+~-]*-rpi) \(= ([0-9][0-9a-z.+:~\-]*)\)$'
[[ "$dependency" =~ $pattern ]]
abi="${BASH_REMATCH[1]}"
version="${BASH_REMATCH[2]}"
apt-get download "linux-image-$abi=$version" raspi-firmware
kernel=(linux-image-"${abi}"_*.deb)
firmware=(raspi-firmware_*.deb)
[[ ${#kernel[@]} -eq 1 && -f "${kernel[0]}" ]]
[[ ${#firmware[@]} -eq 1 && -f "${firmware[0]}" ]]
[[ "$(dpkg-deb -f "${kernel[0]}" Architecture)" == armel ]]
[[ "$(dpkg-deb -f "${kernel[0]}" Version)" == "$version" ]]
[[ "$(dpkg-deb -f "${firmware[0]}" Architecture)" == all ]]
mkdir payload
dpkg-deb -x "${kernel[0]}" payload
dpkg-deb -x "${firmware[0]}" payload
check_payload payload "$abi"
sha256sum -- "${meta[0]}" "${kernel[0]}" "${firmware[0]}"
printf 'trixie_armel_boot_packages=pass; kernel=%s; firmware=%s; board_boot=no\n' \
  "$version" "$(dpkg-deb -f "${firmware[0]}" Version)"

# Stage only open-source kernel inputs for the next local smoke, not Pi firmware.
mkdir -p /opt/simpleoffice-kernel
install -m 0644 "payload/boot/vmlinuz-$abi" /opt/simpleoffice-kernel/zImage
# The Ubuntu QEMU raspi0 device model panics in bcm2835_power_probe with the
# native DTB. Only the emulator copy disables this node. Keep the Debian
# package payload and both ARM64 board images byte-for-byte unchanged.
emulator_dtb=/opt/simpleoffice-kernel/qemu-zero.dtb
install -m 0644 "payload/usr/lib/linux-image-$abi/bcm2835-rpi-zero.dtb" "$emulator_dtb"
pm=/soc/watchdog@7e100000
pm_compatible="$(fdtget -t s "$emulator_dtb" "$pm" compatible)"
[[ " $pm_compatible " == *" brcm,bcm2835-pm "* ]]
fdtput -t s "$emulator_dtb" "$pm" status disabled
[[ "$(fdtget -t s "$emulator_dtb" "$pm" status)" == disabled ]]
echo 'raspi0_test_only: disabled /soc/watchdog@7e100000; native hardware DTB unchanged'
magic="$(od -An -tx1 -j36 -N4 /opt/simpleoffice-kernel/zImage | tr -d '[:space:]')"
printf 'Pi Zero direct boot inputs: ARM zImage magic=%s, model=%s\n' \
  "$magic" "$(fdtget -t s "$emulator_dtb" / model)"
[[ "$magic" == 18286f01 ]]
printf '%s\n' "$abi" > /opt/simpleoffice-kernel/abi
mkdir -p initramfs/{bin,dev,sys}
install -m 0755 /usr/bin/busybox initramfs/bin/busybox
install -m 0755 /tmp/armel_kernel_init.sh initramfs/init
# Test the shared station code on the booted kernel with native Debian Python.
interpreter="$(readlink -f /usr/bin/python3)"
stdlib="$(python3 -I -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
[[ "$interpreter" =~ ^/usr/bin/python3\.[0-9]+$ ]]
[[ "$stdlib" == "/usr/lib/${interpreter##*/}" ]]
mkdir -p initramfs/{usr/bin,usr/lib,opt/simpleoffice,run/station-test}
ln -s usr/lib initramfs/lib
install -m 0755 "$interpreter" initramfs/usr/bin/python3
install -m 0755 /usr/bin/micropython initramfs/usr/bin/micropython
cp -a "$stdlib" initramfs/usr/lib/
# Keep this RAM smoke independent of the GStreamer and camera package stack.
# Copy only linked libraries required by the two runtimes and stdlib extensions.
mapfile -d '' -t extensions < <(find "$stdlib" -type f -name '*.so' -print0)
ldd "$interpreter" /usr/bin/micropython "${extensions[@]}" | awk '
  $2 == "=>" && $3 == "not" { print $0 > "/dev/stderr"; missing=1 }
  $2 == "=>" && $3 ~ /^\// { print $3 }
  $1 ~ /^\// && $2 ~ /^\(/ { print $1 }
  END { if (missing) exit 1 }
' | LC_ALL=C sort -u >runtime-libs
[[ -s runtime-libs ]]
while IFS= read -r lib; do
  case "$lib" in
    /lib/arm-linux-gnueabi/*|/usr/lib/arm-linux-gnueabi/*)
      install -D -m 0644 "$lib" "initramfs/usr/lib/arm-linux-gnueabi/${lib##*/}" ;;
    /lib/ld-linux.so.3|/usr/lib/ld-linux.so.3)
      install -D -m 0755 "$lib" initramfs/usr/lib/ld-linux.so.3 ;;
    *) printf 'Unexpected ARM library path: %s\n' "$lib" >&2; exit 1 ;;
  esac
done <runtime-libs
[[ -s initramfs/usr/lib/ld-linux.so.3 ]]
install -m 0644 /opt/simpleoffice/{station_health.py,check_armel_station_guest.py,device_event_codec.py,portable_codec_fixture.py} \
  initramfs/opt/simpleoffice/
printf '%s\n' '{"schema":1,"station_id":"ci-zero","scanner":"usb-hid"}' >initramfs/opt/simpleoffice/station-test.json
chmod 0700 initramfs/run/station-test
(
  cd initramfs
  find . -print0 | LC_ALL=C sort -z | cpio --null -o -H newc --owner 0:0 --quiet | gzip -n
) >/opt/simpleoffice-kernel/initramfs.cpio.gz
archive_size="$(stat -c %s /opt/simpleoffice-kernel/initramfs.cpio.gz)"
printf 'trixie_armel_ram_fixture_bytes=%s\n' "$archive_size"
if (( archive_size > 32 * 1024 * 1024 )); then
  echo 'ARMv6 RAM-only fixture exceeded its 32 MiB cap' >&2
  exit 1
fi

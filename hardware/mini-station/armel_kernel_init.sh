#!/bin/busybox sh
# PID 1 exclusively for the QEMU kernel smoke's disposable RAM filesystem.
set -eu
[ "$$" = 1 ]
/bin/busybox mount -t devtmpfs devtmpfs /dev
exec >/dev/console 2>&1
/bin/busybox mount -t sysfs sysfs /sys
model="$(/bin/busybox tr -d '\000' </sys/firmware/devicetree/base/model)"
pm="$(/bin/busybox tr -d '\000' </sys/firmware/devicetree/base/soc/watchdog@7e100000/status)"
[ "$pm" = disabled ]
arch="$(/bin/busybox uname -m)"
release="$(/bin/busybox uname -r)"
[ "$model" = 'Raspberry Pi Zero' ]
[ "$arch" = armv6l ]
/bin/busybox chown 65534:65534 /run/station-test
/usr/bin/python3 -B /opt/simpleoffice/check_armel_station_guest.py
printf 'simpleoffice_raspi0_pid1=pass; arch=%s; release=%s; model=%s; pm=qemu-disabled\n' "$arch" "$release" "$model"
# The omitted block also controls hardware reset; the host stops QEMU.
exec /bin/busybox sleep 3600

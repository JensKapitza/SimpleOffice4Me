#!/bin/busybox sh
# PID 1 exclusively for the QEMU kernel smoke's disposable RAM filesystem.
set -eu
[ "$$" = 1 ]
/bin/busybox mount -t devtmpfs devtmpfs /dev
exec >/dev/console 2>&1
/bin/busybox mount -t sysfs sysfs /sys
model="$(/bin/busybox tr -d '\000' </sys/firmware/devicetree/base/model)"
arch="$(/bin/busybox uname -m)"
release="$(/bin/busybox uname -r)"
[ "$model" = 'Raspberry Pi Zero' ]
[ "$arch" = armv6l ]
printf 'simpleoffice_raspi0_pid1=pass; arch=%s; release=%s; model=%s\n' "$arch" "$release" "$model"
/bin/busybox reboot -f

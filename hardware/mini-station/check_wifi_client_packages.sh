#!/bin/sh
# Check the installed client tools, without scanning or changing a radio.
set -eu
[ "$(id -u)" -ne 0 ]
[ "$(dpkg --print-architecture)" = arm64 ]
grep -qx 'VERSION_CODENAME=trixie' /etc/os-release
for package in iw wpasupplicant; do
    [ "$(dpkg-query -W -f='${db:Status-Status}' "$package")" = installed ]
    dpkg-query -W -f='${Package}=${Version}\n' "$package"
done
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
iw --version
wpa_supplicant -v

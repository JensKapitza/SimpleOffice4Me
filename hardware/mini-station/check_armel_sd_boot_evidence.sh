#!/usr/bin/env bash
# Validate the complete, normalized serial transcript of the disposable SD boot.
set -euo pipefail
log="${1:?expected consolidated serial log}"
seeded="${2:-}"
[[ $# -le 2 && -f "$log" && ( -z "$seeded" || "$seeded" == --seed ) ]]
if grep -Eiq 'Kernel panic|Failed to (mount (boot-firmware[.]mount|/boot/firmware)|start (simpleoffice-scanstation-(health|network)|SimpleOffice Scan Station local (boot check|network snapshot)|dbus[.]service|wpa_supplicant[.]service|NetworkManager[.]service))|simpleoffice-scanstation-(health|network)[.]service: (start operation timed out|Failed with result)|You are in emergency mode' "$log"; then
  echo 'Debian did not reach a clean boot' >&2
  exit 1
fi
require_marker() {
  if ! grep -Eq -- "$1" "$log"; then
    printf 'Missing SD boot evidence: %s\n' "$2" >&2
    exit 1
  fi
}
# Name-only status lines prevent systemd from shortening long unit names.
require_marker 'mmcblk0:.*p1 p2' 'SD controller discovered the two partitions'
require_marker 'EXT4-fs [(]mmcblk0p2[)]: mounted filesystem' 'Debian mounted the SD root'
require_marker 'Mounted boot-firmware[.]mount([.]|$)' 'Debian mounted the FAT firmware volume'
require_marker 'Finished simpleoffice-scanstation-health[.]service([.]|$)' 'Station health service finished'
require_marker 'Finished simpleoffice-scanstation-network[.]service([.]|$)' 'Station network snapshot finished'
require_marker 'Started dbus[.]service([.]|$)' 'D-Bus started'
require_marker 'Started NetworkManager[.]service([.]|$)' 'NetworkManager started'
require_marker 'Reached target multi-user[.]target([.]|$)' 'Debian reached the multi-user target'
if [[ "$seeded" == --seed ]]; then
  require_marker '^simpleoffice_armel_cidata_public_key_login=pass$' 'SSH public-key login over guest loopback'
  require_marker '^simpleoffice_armel_gpio_v2_import=pass$' 'libgpiod v2 via Debian system Python as an unprivileged user'
fi

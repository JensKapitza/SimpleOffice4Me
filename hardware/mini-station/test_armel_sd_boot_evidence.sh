#!/usr/bin/env bash
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
check="$here/check_armel_sd_boot_evidence.sh"
for service in health network; do
  grep -Fx 'TimeoutStartSec=45' "$here/simpleoffice-scanstation-$service.service"
  grep -Fx 'DynamicUser=yes' "$here/simpleoffice-scanstation-$service.service"
  grep -Fx 'NoNewPrivileges=yes' "$here/simpleoffice-scanstation-$service.service"
done
grep -Fx 'After=simpleoffice-scanstation-health.service network.target' "$here/simpleoffice-scanstation-network.service"
grep -Fx 'PrivateNetwork=yes' "$here/simpleoffice-scanstation-health.service"
grep -Fx 'RestrictAddressFamilies=AF_UNIX AF_NETLINK' "$here/simpleoffice-scanstation-network.service"
cat >"$work/clean" <<'LOG'
mmcblk0: p1 p2
EXT4-fs (mmcblk0p2): mounted filesystem
Mounted boot-firmware.mount.
Finished simpleoffice-scanstation-health.service.
Finished simpleoffice-scanstation-network.service.
Started dbus.service.
Started NetworkManager.service.
Reached target multi-user.target.
LOG
bash "$check" "$work/clean"
reject() {
  if bash "$check" "$@" >"$work/result" 2>&1; then
    printf 'Unexpectedly accepted: %s\n' "$*" >&2
    exit 1
  fi
}
grep -v 'Finished simpleoffice-scanstation-network.service' "$work/clean" >"$work/missing"
reject "$work/missing"
grep -F 'Station network snapshot finished' "$work/result"
for failure in 'Failed to start simpleoffice-scanstation-network.service.' \
  'simpleoffice-scanstation-network.service: start operation timed out.' \
  "simpleoffice-scanstation-health.service: Failed with result 'timeout'."; do
  cp "$work/clean" "$work/failed"
  printf '%s\n' "$failure" >>"$work/failed"
  reject "$work/failed"
  grep -F 'Debian did not reach a clean boot' "$work/result"
done
reject "$work/clean" --seed
grep -F 'SSH public-key login' "$work/result"
cp "$work/clean" "$work/seeded"
printf '%s\n' simpleoffice_armel_cidata_public_key_login=pass >>"$work/seeded"
reject "$work/seeded" --seed
grep -F 'libgpiod v2' "$work/result"
printf '%s\n' simpleoffice_armel_gpio_v2_import=pass >>"$work/seeded"
bash "$check" "$work/seeded" --seed
printf 'ARMv6 boot evidence regression checks passed\n'

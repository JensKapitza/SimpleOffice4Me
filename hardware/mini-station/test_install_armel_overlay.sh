#!/usr/bin/env bash
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
umask 077
python3 "$here/stage_overlay.py" "$work/overlay" --image-profile trixie-armel-zero
for name in root broken; do
  install -d -m 0755 "$work/$name/"{usr,etc}
done
# Regression: archive copying a private overlay changes the existing /etc mode.
cp -a --no-preserve=ownership "$work/overlay/etc/." "$work/broken/etc/"
[[ "$(stat -c %a "$work/broken/etc")" == 700 ]]
printf 'disposable configuration\n' >"$work/root/etc/preserved"
bash "$here/install_armel_overlay.sh" "$work/overlay" "$work/root"
[[ "$(stat -c %a "$work/root/etc")" == 755 ]]
[[ "$(stat -c %a "$work/root/usr/lib/simpleoffice-scanstation")" == 755 ]]
grep -Fx 'disposable configuration' "$work/root/etc/preserved"
grep -Fx trixie-armel-zero "$work/root/usr/share/simpleoffice-scanstation/image-profile"
[[ "$(readlink "$work/root/etc/systemd/system/multi-user.target.wants/simpleoffice-scanstation-health.service")" == /usr/lib/systemd/system/simpleoffice-scanstation-health.service ]]

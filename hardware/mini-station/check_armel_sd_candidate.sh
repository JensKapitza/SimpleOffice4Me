#!/usr/bin/env bash
# Disposable CI only. No mounts, block devices, physical flashing or publication.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
disk_id="$(python3 -c 'import secrets; v=secrets.randbelow(0xffffffff)+1; print(f"{v:08x}")')"
out="${1:-}"
[[ $# -le 1 ]]
if [[ -n "$out" ]]; then
  [[ ! -e "$out" && ! -L "$out" && -d "$(dirname -- "$out")" ]]
fi
work="$(mktemp -d -t simpleoffice-zero-image.XXXXXXXX)"
tag="simpleoffice-armel-image:${work##*.}"
tag="${tag,,}"
container=''
built=false
cleanup() {
  local rc=$?
  if [[ -n "$container" ]]; then docker rm "$container" >/dev/null || rc=1; fi
  if "$built"; then docker image rm "$tag" >/dev/null || rc=1; fi
  sudo rm -rf -- "$work"
  return "$rc"
}
trap cleanup EXIT
umask 077
bash "$here/test_armel_image_container.sh"
docker build --platform linux/arm/v5 --build-arg "DISK_ID=$disk_id" -t "$tag" \
  -f "$here/Dockerfile.armel-image" "$here"
built=true
# Execute the image's read-only probe with its unprivileged default user.
[[ "$(docker image inspect --format '{{.Config.User}}' "$tag")" == 65534:65534 ]]
docker run --rm --platform linux/arm/v5 --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges "$tag" /bin/sh /tmp/simpleoffice-check-root.sh
container="$(docker create --platform linux/arm/v5 --network none "$tag")"
mkdir -p "$work/root"
# Export a root built above from the pinned base and signed Debian packages.
# Preserve package ownership and metadata; do not extract container mounts.
docker export "$container" | sudo tar -xpf - --numeric-owner \
  --exclude=dev --exclude=proc --exclude=sys --exclude=run --exclude=.dockerenv --exclude=.dockerinit --exclude=tmp/simpleoffice-check-root.sh \
  --exclude=etc/hosts --exclude=etc/hostname --exclude=etc/resolv.conf -C "$work/root"
root="$work/root"
# The workspace stays private (0700), but the guest's filesystem root
# and volatile mountpoints must be traversable by unprivileged services.
sudo chown 0:0 "$root"
sudo chmod 0755 "$root"
sudo install -d -m 0755 "$root/"{dev,proc,sys,run}
sudo test ! -e "$root/.dockerenv"
sudo test ! -e "$root/tmp/simpleoffice-check-root.sh"
printf 'simpleoffice-zero\n' | sudo tee "$root/etc/hostname" >/dev/null
printf '127.0.0.1 localhost\n127.0.1.1 simpleoffice-zero\n' | sudo tee "$root/etc/hosts" >/dev/null
sudo test ! -s "$root/etc/machine-id"
sudo test ! -e "$root/usr/sbin/policy-rc.d"
for unit in cockpit.socket ssh.socket ssh.service; do
  [[ "$(sudo readlink "$root/etc/systemd/system/$unit")" == /dev/null ]]
done
sudo test -z "$(sudo find "$root/etc/ssh" -name 'ssh_host_*' -print -quit)"
sudo test -z "$(sudo find "$root/etc/NetworkManager/system-connections" -type f -print -quit)"

# Reuse the same service/settings overlay as the other Mini-Station images.
python3 "$here/stage_overlay.py" "$work/overlay" --image-profile trixie-armel-zero
# Never copy the private staging directory's modes onto Debian's /etc
# or /usr. A previous archive copy made them inaccessible to D-Bus and
# the unprivileged Station health service.
sudo bash "$here/install_armel_overlay.sh" "$work/overlay" "$root"
sudo install -D -m 0644 "$work/overlay/simpleoffice-scanstation.manifest.json" \
  "$root/usr/share/simpleoffice-scanstation/overlay-manifest.json"
sudo mv -- "$root/boot/firmware" "$work/firmware"
sudo mkdir -m 0755 "$root/boot/firmware"
truncate -s 256M "$work/boot.fat"
mkfs.vfat -F 32 -h 2048 -n SO4ME_BOOT "$work/boot.fat" >/dev/null
sudo mcopy -i "$work/boot.fat" -s "$work/firmware/"* ::
truncate -s 1536M "$work/root.ext4"
sudo mkfs.ext4 -q -F -L SO4ME_ROOT -d "$root" "$work/root.ext4"
fsck.vfat -n "$work/boot.fat"
e2fsck -fn "$work/root.ext4"
for directory in / /etc /usr /usr/lib/simpleoffice-scanstation; do
  debugfs -R "stat $directory" "$work/root.ext4" | grep -Eq 'Type: directory +Mode: +0755'
done
python3 "$here/assemble_armel_sd.py" "$work/boot.fat" "$work/root.ext4" "$work/candidate.img" --disk-id "$disk_id"
sfdisk --json "$work/candidate.img"
mtype -i "$work/boot.fat" ::cmdline.txt | grep -Fw "root=PARTUUID=$disk_id-02"
debugfs -R 'cat /etc/fstab' "$work/root.ext4" | grep -Fx "PARTUUID=$disk_id-02 / ext4 defaults 0 1"
debugfs -R 'cat /usr/share/simpleoffice-scanstation/image-profile' "$work/root.ext4" | grep -Fx trixie-armel-zero
# QEMU's SD model requires a power-of-two backing file. Reserve trailing
# unpartitioned space; neither partition nor its PARTUUID is modified.
[[ "$(stat -c %s "$work/candidate.img")" -lt 2147483648 ]]
truncate -s 2G "$work/candidate.img"
sha256sum "$work/candidate.img"
bash "$here/check_armel_sd_boot.sh" "$work/candidate.img" "$work/firmware" "$disk_id"
if [[ -n "$out" ]]; then
  # Only publish the exact proven disk. The QEMU gate uses a snapshot and
  # already verified that the backing image did not change.
  mkdir -m 0700 -- "$out"
  image=simpleoffice-ministation-trixie-armel-zero-test.img.xz
  xz -T2 -3 --stdout -- "$work/candidate.img" >"$out/$image"
  xz --test -- "$out/$image"
  raw_sha="$(sha256sum -- "$work/candidate.img" | cut -d' ' -f1)"
  python3 - "$disk_id" "$raw_sha" "$out/build.json" <<'PY'
import json
from pathlib import Path
import sys
disk_id, raw_sha, output = sys.argv[1:]
data = {"schema": 1, "distribution": "Debian 13", "architecture": "armel",
        "boards": ["Zero", "Zero W", "Zero WH"], "boot_test": "qemu-raspi0-sd",
        "physical_hardware_tested": False, "disk_id": disk_id,
        "uncompressed_size": 2147483648, "uncompressed_sha256": raw_sha}
Path(output).write_text(json.dumps(data, sort_keys=True) + "\n", encoding="ascii")
PY
  install -m 0644 "$here/README.armel-image.md" "$out/README.md"
  (
    cd -- "$out"
    sha256sum -- "$image" build.json README.md >SHA256SUMS
    sha256sum --check --strict SHA256SUMS
  )
fi
echo 'trixie_armel_sd_candidate=pass; native_kernel_and_rootfs=yes; boot_test=qemu; physical_board_boot=no'

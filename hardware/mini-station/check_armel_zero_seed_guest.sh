#!/usr/bin/env bash
# A throwaway guest accepts a one-use key from separately attached CIDATA.
# Never put test credentials into the downloadable image or hosted artifacts.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
artifact="${1:?expected verified download directory}"
[[ $# -eq 1 ]]
python3 "$here/verify_armel_sd_download.py" "$artifact"
work="$(mktemp -d -t simpleoffice-zero-seed.XXXXXXXX)"
trap 'rm -rf -- "$work"' EXIT
umask 077
disk="$work/test.img"
xz --decompress --stdout -- "$artifact/simpleoffice-ministation-trixie-armel-zero-test.img.xz" >"$disk"
disk_id="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["disk_id"])' "$artifact/build.json")"
firmware="$work/firmware"
mkdir "$firmware"
offset=$((2048 * 512))
mcopy -i "$disk@@$offset" ::config.txt "$firmware/"
kernel="$(sed -n 's/^kernel=//p' "$firmware/config.txt")"
[[ "$kernel" =~ ^vmlinuz-[0-9][0-9a-z.+~-]*-rpi$ ]]
for file in "$kernel" "initrd.img-${kernel#vmlinuz-}" bcm2835-rpi-zero.dtb; do
  mcopy -i "$disk@@$offset" "::$file" "$firmware/"
done
ssh-keygen -q -t ed25519 -N '' -f "$work/accepted"
ssh-keygen -q -t ed25519 -N '' -f "$work/rejected"
python3 "$here/prepare_zero_seed.py" "$work/seed" --public-key "$work/accepted.pub" --user so4me-ci --enable-ssh
# Append test instrumentation to the ephemeral seed only. The generated user,
# authorized key, authentication policy and enablement are unchanged.
python3 - "$work" "$here/armel_zero_seed_acceptance.sh" <<'PY'
import json
from pathlib import Path
import sys
work = Path(sys.argv[1])
user_data = work / "seed/user-data"
marker, config = user_data.read_text("ascii").split("\n", 1)
data = json.loads(config)
data["write_files"] += [
    {"path": "/run/simpleoffice-test-" + name, "owner": "root:root", "permissions": "0600",
     "content": (work / name).read_text("ascii")}
    for name in ("accepted", "rejected")
]
data["write_files"].append({
    "path": "/run/simpleoffice-zero-seed-acceptance", "owner": "root:root", "permissions": "0700",
    "content": Path(sys.argv[2]).read_text("ascii"),
})
data["runcmd"].append(["/bin/bash", "/run/simpleoffice-zero-seed-acceptance"])
user_data.write_text(marker + "\n" + json.dumps(data) + "\n", encoding="ascii")
PY
truncate -s 16M "$work/seed.fat"
mkfs.vfat -n CIDATA "$work/seed.fat" >/dev/null
mcopy -i "$work/seed.fat" "$work/seed/"{user-data,meta-data} ::
bash "$here/check_armel_sd_boot.sh" "$disk" "$firmware" "$disk_id" "$work/seed.fat"

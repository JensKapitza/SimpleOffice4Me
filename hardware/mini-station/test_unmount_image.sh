#!/usr/bin/env bash
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
source "$here/unmount_image.sh"
count=0
delays=0
failures=0
# Do not mount anything in this suite; it exercises the failure/retry control flow.
sudo() {
  [[ $# -eq 3 && "$1" == umount && "$2" == -- && "$3" == /tmp/synthetic-image/root ]] || exit 9
  ((count += 1))
  ((count > failures))
}
sleep() {
  [[ "$1" =~ ^[0-9.]+$ ]] || exit 8
  ((delays += 1))
}
unmount_image_mount /tmp/synthetic-image/root
[[ "$count" == 1 && "$delays" == 0 ]]
count=0 delays=0 failures=2
unmount_image_mount /tmp/synthetic-image/root
[[ "$count" == 3 && "$delays" == 2 ]]
count=0 delays=0 failures=99
if unmount_image_mount /tmp/synthetic-image/root; then
  exit 1
fi
[[ "$count" == 6 && "$delays" == 5 ]]
echo 'image_unmount_control_flow=pass'

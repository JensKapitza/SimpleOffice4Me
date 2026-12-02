#!/usr/bin/env bash
# Run only on an isolated Linux test machine with Docker and ARM binfmt configured.
set -euo pipefail
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
qemu="$(realpath -e "$(command -v qemu-arm-static)")"
work="$(mktemp -d -t simpleoffice-armel.XXXXXXXX)"
image="simpleoffice-armel-smoke:${work##*.}"
built=false
cleanup() {
  local rc=$?
  if "$built"; then docker image rm "$image" >/dev/null || rc=1; fi
  rmdir -- "$work"
  return "$rc"
}
trap cleanup EXIT
docker build --platform linux/arm/v5 --tag "$image" \
  --file "$here/Dockerfile.armel-smoke" "$here"
built=true
docker run --rm --platform linux/arm/v5 --network none --read-only \
  --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=8m \
  --mount "type=bind,source=$qemu,target=/simpleoffice-qemu,readonly" \
  --entrypoint /simpleoffice-qemu "$image" -cpu arm1176 \
  /usr/bin/python3 -B /opt/simpleoffice/test_armel_userspace.py

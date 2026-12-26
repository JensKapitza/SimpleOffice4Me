#!/usr/bin/env bash
# Normalize PyO3's versionless SONAME before running the standard Android wheel repair.
set -euo pipefail

wheel="$1"
dest_dir="$2"
ldpaths="$3"
host_python="$4"
tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT

"$host_python" -m wheel unpack "$wheel" --dest "$tmp/unpacked"
mapfile -t roots < <(find "$tmp/unpacked" -mindepth 1 -maxdepth 1 -type d)
test "${#roots[@]}" -eq 1
root="${roots[0]}"
mapfile -t extensions < <(find "$root" -type f \
  -path '*/cryptography/hazmat/bindings/_rust.abi3*.so')
test "${#extensions[@]}" -eq 1
extension="${extensions[0]}"
LC_ALL=C readelf -h "$extension" | grep -Eq 'Machine:[[:space:]]+AArch64[[:space:]]*$'

needed="$(patchelf --print-needed "$extension")"
if grep -Fxq libpython3.so <<< "$needed"; then
  patchelf --replace-needed libpython3.so libpython3.14.so "$extension"
else
  grep -Fxq libpython3.14.so <<< "$needed"
fi
mkdir "$tmp/normalized"
"$host_python" -m wheel pack "$root" --dest-dir "$tmp/normalized"
mapfile -t normalized_wheels < <(find "$tmp/normalized" -maxdepth 1 -name '*.whl' -type f)
test "${#normalized_wheels[@]}" -eq 1
auditwheel repair --ldpaths "$ldpaths" -w "$dest_dir" "${normalized_wheels[0]}"

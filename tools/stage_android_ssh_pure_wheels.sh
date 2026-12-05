#!/usr/bin/env bash
# Stage the same hash-pinned portable wheels for APK and acceptance builds.
set -euo pipefail
output="${1:?pass the existing wheelhouse directory}"
[[ -d "$output" ]]
fetch_wheel() {
  local url="$1" digest="$2" file
  file="$output/${url##*/}"
  curl -fsS --proto '=https' --max-time 60 --max-filesize 1500000 "$url" -o "$file"
  printf '%s  %s\n' "$digest" "$file" | sha256sum --strict --check -
}
fetch_wheel https://files.pythonhosted.org/packages/13/45/fa0e8d70cb25d2dae06bc238e580a84834f6ca53a4e2408cccc19a78db7b/paramiko-5.1.0-py3-none-any.whl d9fe6d67a9d0bbf3eb85b051d26ab850b678c02d060f32915b944e5ca6d0d9e1
fetch_wheel https://files.pythonhosted.org/packages/5a/de/bbc12563bbf979618d17625a4e753ff7a078523e28d870d3626daa97261a/invoke-3.0.3-py3-none-any.whl f11327165e5cbb89b2ad1d88d3292b5113332c43b8553b494da435d6ec6f5053

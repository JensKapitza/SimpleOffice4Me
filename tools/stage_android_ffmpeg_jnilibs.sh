#!/usr/bin/env bash
# Convert an NDK FFmpeg toolchain build to Android jniLibs-compatible names.
set -euo pipefail
[[ $# == 2 ]] || { echo "Usage: $0 TOOLCHAIN_OUTPUT JNI_LIBS_ABI_DIR" >&2; exit 64; }
input=$(realpath "$1")
output=$(realpath -m "$2")
[[ ! -e "$output" && ! -L "$output" ]] || { echo 'Output already exists' >&2; exit 64; }
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
declare -A names=([ffmpeg]=libffmpeg_tool.so [ffprobe]=libffprobe_tool.so)
shopt -s nullglob
for path in "$input"/lib*.so.*; do
  old=$(basename "$path")
  [[ "$old" =~ ^lib(avcodec|avformat|avfilter|avutil|swresample|swscale)\.so\.[0-9]+$ ]]
  names["$old"]="libsoffmpeg_${BASH_REMATCH[1]}.so"
done
for component in avcodec avformat avfilter avutil swresample swscale; do
  candidates=("$input/lib$component.so."*)
  [[ ${#candidates[@]} == 1 ]] || { echo 'Missing or duplicate FFmpeg component' >&2; exit 1; }
done
for old in "${!names[@]}"; do
  path="$input/$old"
  target="$work/${names[$old]}"
  [[ -f "$path" && ! -L "$path" && ! -e "$target" ]]
  install -m 0755 "$path" "$target"
  if [[ "$old" == lib*.so.* ]]; then
    [[ "$(patchelf --print-soname "$target")" == "$old" ]]
    patchelf --page-size 16384 --set-soname "${names[$old]}" "$target"
  fi
  dependencies=$(patchelf --print-needed "$target")
  while IFS= read -r dependency; do
    [[ -n "$dependency" ]] || continue
    if [[ -v 'names[$dependency]' ]]; then
      patchelf --page-size 16384 --replace-needed "$dependency" "${names[$dependency]}" "$target"
    else
      case "$dependency" in
        libc.so|libm.so|libdl.so|liblog.so|libandroid.so|libz.so) ;;
        *) printf 'Unexpected dependency: %s\n' "$dependency" >&2; exit 1 ;;
      esac
    fi
  done <<< "$dependencies"
  patchelf --page-size 16384 --set-rpath '$ORIGIN' "$target"
  [[ "$(patchelf --print-rpath "$target")" == '$ORIGIN' ]]
  # Check the rewritten object is still suitable for Android 16-KiB pages.
  python3 - "$target" <<'PY'
import struct
import sys
from pathlib import Path
data = Path(sys.argv[1]).read_bytes()
assert data[:6] == b"\x7fELF\x02\x01"
phoff, = struct.unpack_from("<Q", data, 32)
entsize, entries = struct.unpack_from("<HH", data, 54)
loads = [struct.unpack_from("<IIQQQQQQ", data, phoff + entsize * n)
         for n in range(entries)]
assert any(p[0] == 1 for p in loads)
assert all(p[7] >= 16384 and p[2] % 16384 == p[3] % 16384 for p in loads if p[0] == 1)
PY
done
mkdir -- "$output"
cp -R "$work/." "$output/"

#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build the app's local Piper library plus standalone Android acceptance binary.
# No runtime downloads, signing credentials, desktop wheels or Termux.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
out="$(realpath -m "${1:?output directory required}")"
abi="${2:-arm64-v8a}"
case "$abi" in arm64-v8a|x86_64) ;; *) echo 'Unsupported Piper ABI' >&2; exit 2 ;; esac
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
test -n "$sdk"
ndk="$sdk/ndk/30.0.16248370"
cmake="$sdk/cmake/3.22.1/bin/cmake"
ninja="$sdk/cmake/3.22.1/bin/ninja"
test -x "$cmake"
test -x "$ninja"
test -f "$ndk/build/cmake/android.toolchain.cmake"
mkdir -p "$out"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

checkout() {
    local name="$1" repository="$2" commit="$3"
    git init --quiet "$work/$name"
    git -C "$work/$name" fetch --quiet --depth 1 "https://github.com/$repository.git" "$commit"
    git -C "$work/$name" -c advice.detachedHead=false checkout --quiet --detach FETCH_HEAD
    [[ "$(git -C "$work/$name" rev-parse HEAD)" == "$commit" ]]
}
checkout piper OHF-Voice/piper1-gpl 639388b6317fc4731e91d53da42aea68fd4166ff # v1.8.0
checkout espeak espeak-ng/espeak-ng 212928b394a96e8fd2096616bfd54e17845c48f6 # upstream Piper pin

# Take only the plain CPU native object and version-matched public headers.
# Never add this AAR's Java package, telemetry ContentProvider or manifest.
ort_version=1.30.0
ort_name="onnxruntime-android-$ort_version.aar"
ort_sha=e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1
ort_maven="https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/$ort_version"
# Leave longer gaps after upstream throttling. Bound retries and retain both
# digest checks before any native asset can be extracted or packaged.
ort_retry=(--retry 4 --retry-delay 15 --retry-max-time 120)
printf 'Fetching pinned ONNX Runtime %s AAR from Maven Central\n' "$ort_version"
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    "${ort_retry[@]}" --max-time 180 -o "$work/$ort_name" "$ort_maven/$ort_name"
echo "$ort_sha  $work/$ort_name" | sha256sum --strict --check
# Cross-check the independently pinned SHA-256 with Maven Central's publisher
# checksum. A missing or malformed checksum is not a successful build.
printf 'Fetching publisher ONNX Runtime %s checksum from Maven Central\n' "$ort_version"
curl --fail --silent --show-error --proto '=https' "${ort_retry[@]}" \
    --max-time 60 -o "$work/ort.sha1" "$ort_maven/$ort_name.sha1"
official_sha1=$(tr -d '[:space:]' < "$work/ort.sha1")
[[ "$official_sha1" =~ ^[0-9a-f]{40}$ ]]
echo "$official_sha1  $work/$ort_name" | sha1sum --strict --check
mkdir -p "$work/ort"
unzip -q "$work/$ort_name" "jni/$abi/libonnxruntime.so" 'headers/*.h' -d "$work/ort"

# Keep the C++ environment local and disable telemetry before loading a model.
python3 - "$work/piper/libpiper/src/piper.cpp" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
source = path.read_text()
needle = 'static Ort::Env ort_env{ORT_LOGGING_LEVEL_WARNING, "piper"};'
if source.count(needle) != 1:
    raise SystemExit("Unexpected upstream Piper ORT initialization")
path.write_text(source.replace(needle, """static Ort::Env ort_env = [] {
    Ort::Env env{ORT_LOGGING_LEVEL_WARNING, "piper"};
    env.DisableTelemetryEvents();
    return env;
  }();"""))
PY

# Use a host executable to compile pronunciation data, not an Android binary.
# It is built from the same commit/configuration as the Android phonemizer.
voice_opts=(-DUSE_ASYNC=OFF -DUSE_MBROLA=OFF -DUSE_LIBSONIC=OFF -DUSE_LIBPCAUDIO=OFF
            -DUSE_KLATT=OFF -DUSE_SPEECHPLAYER=OFF -DENABLE_TESTS=OFF -DBUILD_TESTING=OFF)
"$cmake" -S "$work/espeak" -B "$work/espeak-host" -G Ninja \
    -DCMAKE_MAKE_PROGRAM="$ninja" -DCMAKE_BUILD_TYPE=Release "${voice_opts[@]}"
"$cmake" --build "$work/espeak-host" --target data --parallel 2

"$cmake" -S "$root/android/apk/app/src/main/cpp/piper" -B "$work/android" -G Ninja \
    -DCMAKE_MAKE_PROGRAM="$ninja" -DCMAKE_TOOLCHAIN_FILE="$ndk/build/cmake/android.toolchain.cmake" \
    -DCMAKE_BUILD_TYPE=Release -DANDROID_ABI="$abi" -DANDROID_PLATFORM=android-26 \
    -DANDROID_STL=c++_static -DPIPER_DIR="$work/piper" -DESPEAK_DIR="$work/espeak" \
    -DORT_DIR="$work/ort"
"$cmake" --build "$work/android" --target piper_native_acceptance --parallel 2

readelf="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf"
for obj in "$work/android/libsimpleoffice_piper.so" "$work/ort/jni/$abi/libonnxruntime.so"; do
    mapfile -t loads < <("$readelf" -lW "$obj" | awk '$1 == "LOAD" {print $NF}')
    (( ${#loads[@]} > 0 ))
    for alignment in "${loads[@]}"; do
        if ! [[ "$alignment" =~ ^0x[0-9a-f]+$ ]] || (( alignment < 16384 )); then
            echo "Android Piper ELF LOAD is not 16 KiB aligned: $obj" >&2
            exit 1
        fi
    done
    header=$("$readelf" -h "$obj")
    if [[ "$abi" == arm64-v8a ]]; then grep -q 'Machine:.*AArch64' <<<"$header"
    else grep -q 'Machine:.*X86-64' <<<"$header"; fi
done

# Stage package payload but do not modify an existing app or release.
install -D -m 0644 "$work/android/libsimpleoffice_piper.so" "$out/jni/$abi/libsimpleoffice_piper.so"
install -D -m 0644 "$work/ort/jni/$abi/libonnxruntime.so" "$out/jni/$abi/libonnxruntime.so"
install -D -m 0755 "$work/android/piper_native_acceptance" "$out/test/$abi/piper_native_acceptance"
mkdir -p "$out/assets/android-piper/licenses"
piper_assets="$out/assets/android-piper"
install -m 0644 "$work/piper/COPYING" "$piper_assets/licenses/Piper-COPYING"
install -m 0644 "$work/espeak/COPYING" "$piper_assets/licenses/eSpeak-NG-COPYING"
ort_source=f2c39fe2f838cf35ce7da92824f5a5e3ee6e88a7 # v1.30.0
for notice in LICENSE ThirdPartyNotices.txt; do
    curl --fail --silent --show-error --proto '=https' --max-time 60 \
        "https://raw.githubusercontent.com/microsoft/onnxruntime/$ort_source/$notice" \
        -o "$piper_assets/licenses/ONNX-$notice"
    test -s "$piper_assets/licenses/ONNX-$notice"
done
# Preserve deterministic gzip bytes under an opaque APK asset suffix.
# Android packaging can interpret .gz assets instead of copying them verbatim.
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
    -C "$work/espeak-host" -cf - espeak-ng-data | gzip -n > "$piper_assets/espeak-data-v1.bundle"
printf '%s\n' "Piper v1.8.0, eSpeak NG 212928b394a96e8fd2096616bfd54e17845c48f6, ONNX Runtime $ort_version" \
    > "$piper_assets/licenses/versions.txt"

# Corresponding GPL source for the APK objects, including the ONNX Runtime
# hardening edit above and our exact Android build configuration.
source="$work/source/python-app"
mkdir -p "$source/upstream" "$source/android/apk/app/src/main/cpp" "$source/tools"
cp -R "$work/piper" "$source/upstream/piper1-gpl"
cp -R "$work/espeak" "$source/upstream/espeak-ng"
cp -R "$root/android/apk/app/src/main/cpp/piper" "$source/android/apk/app/src/main/cpp/"
cp "$root/tools/build_android_piper.sh" "$source/tools/"
cp -R "$piper_assets/licenses" "$source/licenses"
tar --exclude=.git --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
    -C "$work/source" -cf - python-app | gzip -n > "$out/piper-corresponding-source.tar.gz"

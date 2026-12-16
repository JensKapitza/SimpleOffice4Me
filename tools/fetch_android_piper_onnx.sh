#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Only debug acceptance workflows opt in to the dependency cache.
set -euo pipefail

out="${1:?private output directory required}"
cache="${SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE:-}"
ort_version=1.30.0
ort_name="onnxruntime-android-$ort_version.aar"
ort_sha=e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1
ort_maven="https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/$ort_version"
ort_retry=(--retry 4 --retry-delay 15 --retry-max-time 120)

if [[ -n "$cache" && ( -e "$cache" || -L "$cache" ) ]]; then
    [[ -d "$cache" && ! -L "$cache" ]]
    for name in "$ort_name" ort.sha1; do
        [[ -f "$cache/$name" && ! -L "$cache/$name" ]]
    done
    [[ $(stat -c '%s' "$cache/ort.sha1") -le 256 ]]
    cp -- "$cache/$ort_name" "$cache/ort.sha1" "$out/"
    hit=true
else
    printf 'Fetching pinned ONNX Runtime %s AAR from Maven Central\n' "$ort_version"
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
        "${ort_retry[@]}" --max-time 180 -o "$out/$ort_name" "$ort_maven/$ort_name"
    printf 'Fetching publisher ONNX Runtime %s checksum from Maven Central\n' "$ort_version"
    curl --fail --silent --show-error --proto '=https' "${ort_retry[@]}" \
        --max-time 60 -o "$out/ort.sha1" "$ort_maven/$ort_name.sha1"
    hit=false
fi

# Both values are checked on both paths before the caller can extract anything.
printf '%s  %s\n' "$ort_sha" "$out/$ort_name" | sha256sum --strict --check
[[ $(stat -c '%s' "$out/ort.sha1") -le 256 ]]
official_sha1=$(tr -d '[:space:]' < "$out/ort.sha1")
[[ "$official_sha1" =~ ^[0-9a-f]{40}$ ]]
printf '%s  %s\n' "$official_sha1" "$out/$ort_name" | sha1sum --strict --check
if [[ "$hit" == true ]]; then
    printf 'Verified cached ONNX Runtime AAR and publisher checksum\n'
elif [[ -n "$cache" ]]; then
    mkdir -m 700 -- "$cache"
    install -m 600 -- "$out/$ort_name" "$out/ort.sha1" "$cache/"
fi

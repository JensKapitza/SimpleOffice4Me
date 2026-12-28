#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Debug acceptance and release acquisition have separate explicit modes.
set -euo pipefail

out="${1:?private output directory required}"
cache="${SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE:-}"
release_mode=
input=
if [[ "$#" == 3 ]]; then
    [[ -z "$cache" ]] || { echo 'Release ONNX input must not use the test cache.' >&2; exit 64; }
    case "$2" in
        --release-cache) release_mode=acquire; cache="$3" ;;
        --release-input) release_mode=consume; input="$3" ;;
        *) exit 64 ;;
    esac
    [[ -n "$3" ]] || exit 64
elif [[ "$#" != 1 ]]; then
    exit 64
fi
[[ -d "$out" && ! -L "$out" ]] || exit 64
ort_version=1.30.0
ort_name="onnxruntime-android-$ort_version.aar"
ort_sha=e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1
ort_maven="https://repo.maven.apache.org/maven2/com/microsoft/onnxruntime/onnxruntime-android/$ort_version"
ort_retry=(--retry 4 --retry-delay 15 --retry-max-time 120)

# A release input is exactly the two pinned dependency files, never a build cache.
# Missing/partial/tampered release input is a hard failure, not a network retry.
if [[ -n "$release_mode" ]]; then
    for name in "$ort_name" ort.sha1; do
        [[ ! -e "$out/$name" && ! -L "$out/$name" ]] || exit 64
    done
fi
if [[ "$release_mode" == acquire && ( -e "$cache" || -L "$cache" ) ]]; then
    input="$cache"
elif [[ -z "$release_mode" && -n "$cache" && ( -e "$cache" || -L "$cache" ) ]]; then
    input="$cache"
fi
if [[ -n "$input" ]]; then
    if ! [[ -d "$input" && ! -L "$input" ]]; then
        echo 'Missing or invalid ONNX dependency input.' >&2
        exit 1
    fi
    if [[ -n "$release_mode" && $(find "$input" -mindepth 1 -maxdepth 1 -printf '.' | wc -c) -ne 2 ]]; then
        echo 'Incomplete or unexpected ONNX release dependency files.' >&2
        exit 1
    fi
    for name in "$ort_name" ort.sha1; do
        [[ -f "$input/$name" && ! -L "$input/$name" ]] || {
            printf 'Missing or invalid ONNX dependency file: %s\n' "$name" >&2
            exit 1
        }
    done
    [[ $(stat -c '%s' "$input/ort.sha1") -le 256 ]]
    cp -- "$input/$ort_name" "$input/ort.sha1" "$out/"
    hit=true
elif [[ "$release_mode" == consume ]]; then
    exit 64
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
    if [[ "$release_mode" == consume ]]; then
        printf 'Verified current-run ONNX Runtime release input and publisher checksum\n'
    else
        printf 'Verified cached ONNX Runtime AAR and publisher checksum\n'
    fi
elif [[ -n "$cache" ]]; then
    mkdir -m 700 -- "$cache"
    install -m 600 -- "$out/$ort_name" "$out/ort.sha1" "$cache/"
fi

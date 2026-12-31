#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Disposable hosted test only. Fetch exact source/fixtures first; all native
# builds, conversion and host inference then run with no network namespace.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && $# == 1 && -d ${RUNNER_TEMP:-} ]]
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
stage=$(realpath -m -- "$1")
[[ "$stage" == "$RUNNER_TEMP/"* && ! -e "$stage" ]]
mkdir -p "$stage"/{assets,jni/arm64-v8a,receipt}
work=$(mktemp -d "$RUNNER_TEMP/gguf-build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:?Android SDK required}}
ndk="$sdk/ndk/30.0.16248370"
cmake="$sdk/cmake/3.22.1/bin/cmake"
ninja="$sdk/cmake/3.22.1/bin/ninja"
readelf="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf"
[[ -x "$cmake" && -x "$ninja" && -x "$readelf" && -f "$ndk/build/cmake/android.toolchain.cmake" ]]
source_commit=5ddea817bd72a4963cc769c8c81ca11a7e0a6b40
source="$work/llama.cpp"
git init --quiet "$source"
(ulimit -f 262144; timeout 180 git -C "$source" -c transfer.fsckobjects=true -c fetch.fsckobjects=true \
    fetch --quiet --depth 1 --no-tags https://github.com/ggml-org/llama.cpp.git "$source_commit")
git -C "$source" -c advice.detachedHead=false checkout --detach --quiet FETCH_HEAD
[[ "$(git -C "$source" rev-parse HEAD)" == "$source_commit" ]]
[[ "$(git -C "$source" hash-object LICENSE)" == e7dca554bcb802f98408383a864404e3aa4eacca ]]
[[ "$(git -C "$source" hash-object include/llama.h)" == ad6da2f125f5ee7b9005802d59c9a1c98804b53f ]]
[[ "$(git -C "$source" hash-object examples/convert-llama2c-to-ggml/convert-llama2c-to-ggml.cpp)" == 3513c9d10ec8bb29f8279d15ddaec0de95ea7839 ]]
if git -C "$source" ls-files -s | grep '^160000 '; then echo 'Unexpected source submodule' >&2; exit 1; fi
[[ ! -s "$source/.gitmodules" ]]
# Expected hashes published by the original author for this test-only fixture.
# No model or converted model is uploaded as a CI artifact or release asset.
fixture_rev=0bd21da7698eaf29a0d7de3992de8a46ef624add
fixture_url="https://huggingface.co/karpathy/tinyllamas/resolve/$fixture_rev/stories260K"
while read -r digest file; do
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
        --max-time 60 --max-filesize 1200000 -o "$work/$file" "$fixture_url/$file"
    [[ -s "$work/$file" && $(wc -c < "$work/$file") -le 1200000 ]]
    printf '%s  %s\n' "$digest" "$work/$file" | sha256sum --strict --check
done <<'HASHES'
b0a507e7ad0f626624f17112325e66691f9076d622e1d3274d103d00299f2696 stories260K.bin
037cb335abb25d1fa9e8ecae30ed2a3a8ace9302862ebcdc05d51a6bbb10c312 tok512.bin
HASHES
# A private network namespace on this disposable runner, not a host route
# modification. Drop back to runner UID/GID before invoking any source binary.
offline() {
    local seconds=$1; shift
    timeout --kill-after=5s "$seconds" sudo -n unshare --net -- setpriv \
        --reuid="$(id -u)" --regid="$(id -g)" --clear-groups --no-new-privs -- "$@"
}
offline 10 sh -ec 'ipv4=$(ip -4 route); ipv6=$(ip -6 route); test -z "$ipv4" && test -z "$ipv6"'
python3 "$root/tools/gguf_preflight_host_acceptance.py"
project="$root/tests/android-gguf-smoke/native"
offline 90 "$cmake" -S "$project" -B "$work/host" -G Ninja \
    -DCMAKE_MAKE_PROGRAM="$ninja" -DCMAKE_BUILD_TYPE=Release -DGGUF_LLAMA_SOURCE="$source"
offline 1800 "$cmake" --build "$work/host" --parallel 2 --target llama-convert-llama2c-to-ggml gguf_host_acceptance
offline 120 "$work/host/bin/llama-convert-llama2c-to-ggml" --copy-vocab-from-model "$work/tok512.bin" \
    --llama2c-model "$work/stories260K.bin" --llama2c-output-model "$stage/assets/fixture.gguf"
[[ -s "$stage/assets/fixture.gguf" && $(wc -c < "$stage/assets/fixture.gguf") -le 16777216 ]]
host_model_before=$(python3 "$root/tools/gguf_inference_receipt.py" model "$stage/assets/fixture.gguf")
offline 120 "$work/host/bin/gguf_host_acceptance" "$stage/assets/fixture.gguf" > "$stage/receipt/host-output.txt"
host_model_after=$(python3 "$root/tools/gguf_inference_receipt.py" model "$stage/assets/fixture.gguf")
[[ "$host_model_before" == "$host_model_after" ]]
python3 "$root/tools/gguf_inference_receipt.py" host "$stage/receipt/host-output.txt"
offline 90 "$cmake" -S "$project" -B "$work/android" -G Ninja \
    -DCMAKE_MAKE_PROGRAM="$ninja" -DCMAKE_TOOLCHAIN_FILE="$ndk/build/cmake/android.toolchain.cmake" \
    -DCMAKE_BUILD_TYPE=Release -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-28 \
    -DANDROID_STL=c++_static -DGGUF_LLAMA_SOURCE="$source"
offline 1800 "$cmake" --build "$work/android" --parallel 2 --target gguf_smoke simpleoffice_gguf
for library in libgguf_smoke.so libsimpleoffice_gguf.so; do
    elf="$work/android/bin/$library"
    [[ -s "$elf" ]]
    "$readelf" -h "$elf" | grep 'Machine:.*AArch64'
    mapfile -t loads < <("$readelf" -lW "$elf" | awk '$1 == "LOAD" {print $NF}')
    (( ${#loads[@]} > 0 ))
    for alignment in "${loads[@]}"; do
        [[ "$alignment" =~ ^0x[0-9a-f]+$ ]] && (( alignment >= 16384 ))
    done
    install -m 0644 "$elf" "$stage/jni/arm64-v8a/$library"
done
product_symbols=$("$readelf" --dyn-syms --wide "$stage/jni/arm64-v8a/libsimpleoffice_gguf.so")
smoke_symbols=$("$readelf" --dyn-syms --wide "$stage/jni/arm64-v8a/libgguf_smoke.so")
grep 'Java_de_simpleoffice4me_android_gguf_GgufNativeInference_infer
install -m 0644 "$source/LICENSE" "$stage/receipt/llama-MIT-LICENSE.txt"
python3 "$root/tools/gguf_inference_receipt.py" build "$stage" "$work/host/bin/gguf_host_acceptance" \
    "$work/host/bin/llama-convert-llama2c-to-ggml" "$(git -C "$source" rev-parse HEAD^{tree})" \
    "$host_model_before" "$host_model_after"
 <<<"$product_symbols"
grep 'Java_de_simpleoffice4me_android_gguf_GgufNativeInference_cancel
install -m 0644 "$source/LICENSE" "$stage/receipt/llama-MIT-LICENSE.txt"
python3 "$root/tools/gguf_inference_receipt.py" build "$stage" "$work/host/bin/gguf_host_acceptance" \
    "$work/host/bin/llama-convert-llama2c-to-ggml" "$(git -C "$source" rev-parse HEAD^{tree})" \
    "$host_model_before" "$host_model_after"
 <<<"$product_symbols"
if grep 'Java_de_simpleoffice4me_ggufsmoke_' <<<"$product_symbols" ||
        grep 'Java_de_simpleoffice4me_android_gguf_GgufNativeInference_' <<<"$smoke_symbols"; then
    echo 'Product and fixture JNI symbols must be separate' >&2; exit 1
fi
install -m 0644 "$source/LICENSE" "$stage/receipt/llama-MIT-LICENSE.txt"
python3 "$root/tools/gguf_inference_receipt.py" build "$stage" "$work/host/bin/gguf_host_acceptance" \
    "$work/host/bin/llama-convert-llama2c-to-ggml" "$(git -C "$source" rev-parse HEAD^{tree})" \
    "$host_model_before" "$host_model_after"

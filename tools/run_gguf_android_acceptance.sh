#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Only the disposable hosted debug fixture APK; x86_64 guest/native ARM64 bridge.
set -euo pipefail
[[ ${GITHUB_ACTIONS:-} == true && $# == 2 && -d ${RUNNER_TEMP:-} && -c /dev/kvm ]]
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
stage=$(realpath -- "$1")
apk=$(realpath -- "$2")
[[ "$stage" == "$RUNNER_TEMP/"* ]]
sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:?Android SDK required}}
adb="$sdk/platform-tools/adb"
image='system-images;android-35;google_apis;x86_64'
serial=emulator-5578
avd=simpleoffice-gguf-acceptance
before=$(python3 "$root/tools/gguf_inference_receipt.py" check-apk "$stage" "$apk")
model_hash=$(sha256sum "$stage/assets/fixture.gguf"); model_hash=${model_hash%% *}
permissions=$("$sdk/build-tools/35.0.0/aapt" dump permissions "$apk")
if grep -q 'android.permission.INTERNET' <<<"$permissions"; then
    echo 'Unexpected INTERNET permission in fixture APK' >&2; exit 1
fi
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then sudo chown "$(id -u):$(id -g)" /dev/kvm; fi
timeout 480 "$sdk/cmdline-tools/latest/bin/sdkmanager" 'platform-tools' 'emulator' "$image"
export ANDROID_USER_HOME
ANDROID_USER_HOME=$(mktemp -d "$RUNNER_TEMP/android-gguf.XXXXXXXX")
export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
mkdir -p "$ANDROID_AVD_HOME"
printf 'no\n' | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd -n "$avd" -k "$image" -p "$ANDROID_AVD_HOME/$avd.avd"
timeout 30 "$adb" start-server
[[ $(timeout 10 "$adb" devices | awk 'NR>1 && NF {n++} END {print n+0}') == 0 ]]
"$sdk/emulator/emulator" -avd "$avd" -port 5578 -no-window -no-audio -no-boot-anim \
    -no-snapshot -wipe-data -gpu swiftshader_indirect >"$ANDROID_USER_HOME/emulator.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
a() { timeout 120 "$adb" -s "$serial" "$@"; }
property() { timeout 5 "$adb" -s "$serial" shell getprop "$1" | tr -d '\r'; }
for ((i=0;i<80;i++)); do
    kill -0 "$pid"
    if [[ $(property sys.boot_completed 2>/dev/null) == 1 ]]; then break; fi
    sleep 3
done
[[ $(property sys.boot_completed) == 1 && $(property ro.boot.qemu.avd_name) == "$avd" ]]
[[ $(property ro.product.cpu.abi) == x86_64 && ",$(property ro.product.cpu.abilist)," == *,arm64-v8a,* ]]
bridge=$(property ro.dalvik.vm.native.bridge); [[ -n "$bridge" && "$bridge" != 0 ]]
api=$(property ro.build.version.sdk); [[ "$api" == 35 ]]
offline_adb() { timeout 8 "$adb" -s "$serial" "$@"; }
# Borrow the existing Piper offline requirement: require exactly one default
# network marker = none and airplane mode twice, before and after the test.
offline() {
    [[ $(property ro.boot.qemu.avd_name) == "$avd" ]] && kill -0 "$pid"
    offline_adb shell cmd connectivity airplane-mode enable
    offline_adb shell svc wifi disable
    offline_adb shell svc data disable
    offline_adb emu gsm data unregistered >/dev/null 2>&1 || true
    local stable=0 state radio
    for ((i=0;i<12;i++)); do
        state=$(offline_adb shell dumpsys -t 4 connectivity | tr -d '\r' | awk '
            /^[[:space:]]*Active default network:/ {sub(/^[[:space:]]*Active default network:[[:space:]]*/, ""); sub(/[[:space:]]+$/, ""); value=$0; n++}
            END {if(n==1 && value=="none") print "none"; else print "unknown"}')
        radio=$(offline_adb shell settings get global airplane_mode_on | tr -d '\r')
        if [[ "$state" == none && "$radio" == 1 ]]; then
            ((stable+=1)); if ((stable==2)); then return 0; fi
        else stable=0; fi
        sleep 1
    done
    echo 'Could not verify offline disposable emulator' >&2; return 1
}
offline
a install "$apk"
offline
[[ $(python3 "$root/tools/gguf_inference_receipt.py" check-apk "$stage" "$apk") == "$before" ]]
timeout 360 "$adb" -s "$serial" shell am instrument -w -r -e fixture_sha256 "$model_hash" \
    de.simpleoffice4me.ggufsmoke/.GgufAcceptance | tr -d '\r' > "$ANDROID_USER_HOME/inference.log"
offline
python3 "$root/tools/gguf_inference_receipt.py" finish "$stage" "$apk" "$before" "$ANDROID_USER_HOME/inference.log"
echo 'GGUF CPU host and translated ARM64 JNI emulator outputs verified against same fixture.'

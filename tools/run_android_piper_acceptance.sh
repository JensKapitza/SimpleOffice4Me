#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run only against a fresh, disposable GitHub runner Android emulator.
set -euo pipefail

apk="${1:?acceptance APK is required}"
test_apk="${2:-}"
ffmpeg_test_apk="${3:-}"
pdf_test_apk="${4:-}"
if [[ $# == 4 ]]; then
    test -f "$test_apk" && test -f "$ffmpeg_test_apk" && test -f "$pdf_test_apk"
elif (( $# > 2 )); then
    exit 64
fi
if [[ -n "$test_apk" ]]; then test -f "$test_apk"; fi
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
test -n "$sdk"
test -f "$apk"
[[ "${GITHUB_ACTIONS:-}" == true && -c /dev/kvm ]]
adb="$sdk/platform-tools/adb"
serial=emulator-5572
avd=simpleoffice-piper-acceptance
image='system-images;android-35;google_apis;x86_64'
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
    sudo chown "$(id -u):$(id -g)" /dev/kvm
fi
timeout 480 "$sdk/cmdline-tools/latest/bin/sdkmanager" 'platform-tools' 'emulator' "$image"
export ANDROID_USER_HOME
ANDROID_USER_HOME=$(mktemp -d "${RUNNER_TEMP:?}/android-piper.XXXXXX")
export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
mkdir -p "$ANDROID_AVD_HOME"
printf 'no\n' | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd \
    -n "$avd" -k "$image" -p "$ANDROID_AVD_HOME/$avd.avd"
timeout 30 "$adb" start-server
"$sdk/emulator/emulator" -avd "$avd" -port 5572 -no-window -no-audio -no-boot-anim \
    -no-snapshot -wipe-data -gpu swiftshader_indirect >"$ANDROID_USER_HOME/emulator.log" 2>&1 &
emulator_pid=$!
trap 'status=$?; kill "$emulator_pid" 2>/dev/null || true; if ((status != 0)); then tail -n 50 "$ANDROID_USER_HOME/emulator.log"; fi' EXIT
a() { timeout 120 "$adb" -s "$serial" "$@"; }
property() { timeout 5 "$adb" -s "$serial" shell getprop "$1" | tr -d '\r'; }
for ((i=0; i<60; i++)); do
    kill -0 "$emulator_pid"
    if [[ "$(property sys.boot_completed 2>/dev/null)" == 1 ]]; then break; fi
    sleep 3
done
[[ "$(property sys.boot_completed)" == 1 && "$(property ro.boot.qemu.avd_name)" == "$avd" ]]
[[ ",$(property ro.product.cpu.abilist)," == *,arm64-v8a,* ]]
a shell cmd connectivity airplane-mode enable
a shell svc wifi disable
a shell svc data disable
a install "$apk"
if [[ -n "$test_apk" ]]; then
    a install -t "$test_apk"
    component=de.simpleoffice4me.android.test/de.simpleoffice4me.android.AndroidPiperAcceptance
else
    component=de.simpleoffice4me.pipersmoke/.PiperAcceptance
fi
a shell input keyevent KEYCODE_WAKEUP
a shell wm dismiss-keyguard
# -r is required: the human formatter prints stream output but can omit the
# final instrumentation code. Keep both independent checks in raw output.
timeout 360 "$adb" -s "$serial" shell am instrument -w -r "$component" |
    tr -d '\r' | tee "$ANDROID_USER_HOME/acceptance.log"
if ! grep -Fxq 'INSTRUMENTATION_RESULT: stream=PIPER_NATIVE_OFFLINE_ACCEPTANCE_OK' \
    "$ANDROID_USER_HOME/acceptance.log"; then
    echo 'Android Piper instrumentation did not return the offline success marker' >&2
    exit 1
fi
if ! awk '
    /^INSTRUMENTATION_CODE: / { codes++; result = $2 }
    END { exit !(codes == 1 && result == "-1") }
' "$ANDROID_USER_HOME/acceptance.log"; then
    echo 'Android Piper instrumentation did not finish with a single success code' >&2
    exit 1
fi

# Optional release-variant case: all runners carry the same disposable signing
# certificate and test the same installed application without using run-as.
if [[ -n "$ffmpeg_test_apk" && -n "$pdf_test_apk" ]]; then
    run_exact_instrumentation() {
        local package=$1 component=$2 marker=$3
        shift 3
        a uninstall de.simpleoffice4me.android.test
        a install -t "$package"
        timeout 180 "$adb" -s "$serial" shell am instrument -w -r -e disposable yes "$@" \
            "de.simpleoffice4me.android.test/de.simpleoffice4me.android.$component" |
            tr -d '\r' | tee "$ANDROID_USER_HOME/acceptance-extra.log"
        grep -Fxq "INSTRUMENTATION_RESULT: $marker" "$ANDROID_USER_HOME/acceptance-extra.log"
        awk '/^INSTRUMENTATION_CODE: / { codes++; result = $2 }
             END { exit !(codes == 1 && result == "-1") }' "$ANDROID_USER_HOME/acceptance-extra.log"
    }
    run_exact_instrumentation "$ffmpeg_test_apk" ManagedContactsProviderAcceptance \
        'simpleoffice_ffmpeg_apk=pass' -e ffmpeg yes
    run_exact_instrumentation "$pdf_test_apk" AndroidPdfOcrAcceptance \
        'simpleoffice_pdf_ocr_android=pass'
fi

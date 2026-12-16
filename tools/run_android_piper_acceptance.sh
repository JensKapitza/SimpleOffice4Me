#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run only against a fresh, disposable GitHub runner Android emulator.
set -euo pipefail

apk="${1:?acceptance APK is required}"
test_apk="${2:-}"
ffmpeg_test_apk="${3:-}"
pdf_test_apk="${4:-}"
release_rehearsal=false
if [[ $# == 4 ]]; then
    test -f "$test_apk" && test -f "$ffmpeg_test_apk" && test -f "$pdf_test_apk"
    release_rehearsal=true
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
# Recheck release-media isolation across the deferred instrumentation installs.
offline_adb() { timeout 8 "$adb" -s "$serial" "$@"; }
default_network_state() {
    local report
    if ! report="$(offline_adb shell dumpsys -t 4 connectivity 2>/dev/null | tr -d '\r')"; then
        printf '%s\n' unknown
        return
    fi
    # ConnectivityService emits the exact default id or "none". Keep only
    # fixed transport classifications; never print IPs, SSIDs or raw dumps.
    awk '
        /^[[:space:]]*Active default network:/ {
            identifier = $0
            sub(/^[[:space:]]*Active default network:[[:space:]]*/, "", identifier)
            sub(/[[:space:]]+$/, "", identifier)
            matches++
        }
        /^[[:space:]]*NetworkAgentInfo\{/ && match($0, /network\{[0-9]+\}/) {
            number = substr($0, RSTART + 8, RLENGTH - 9)
            if (match($0, /Transports: [A-Z_|]+/)) {
                transport[number] = substr($0, RSTART + 12, RLENGTH - 12)
            }
        }
        END {
            if (matches != 1) print "unknown"
            else if (identifier == "none") print "none"
            else if (identifier !~ /^[0-9]+$/) print "unknown"
            else if (transport[identifier] == "WIFI") print "wifi"
            else if (transport[identifier] == "CELLULAR") print "cellular"
            else if (transport[identifier] == "ETHERNET") print "ethernet"
            else print "active-other"
        }
    ' <<<"$report"
}
prepare_release_media_offline() {
    local stage=$1 state=unknown radio=unknown airplane=unknown modem start=$SECONDS stable=0
    local attempt
    # Exit before any network writes if the serial no longer identifies our fresh AVD.
    if ! kill -0 "$emulator_pid" || [[ "$(property ro.boot.qemu.avd_name)" != "$avd" ]]; then
        echo 'Android release media: offline controls require the disposable AVD' >&2
        return 1
    fi
    if ! offline_adb shell cmd connectivity airplane-mode enable ||
        ! offline_adb shell svc wifi disable || ! offline_adb shell svc data disable; then
        printf 'Android release media: failed to disable emulator connectivity (%s)\n' "$stage" >&2
        return 1
    fi
    # Only the emulator console can unregister the simulated modem itself.
    # An AVD without that console feature must still prove offline below.
    if ! modem="$(offline_adb emu gsm data unregistered 2>/dev/null | tr -d '\r')" ||
        [[ "$modem" != OK ]]; then
        echo 'Android release media: emulator modem unregister not confirmed; checking Android state' >&2
    fi
    for ((attempt=0; attempt<12 && SECONDS-start<35; attempt++)); do
        state="$(default_network_state)"
        airplane="$(offline_adb shell settings get global airplane_mode_on 2>/dev/null | tr -d '\r')" || airplane=
        case "$airplane" in
            1) radio=on ;;
            0) radio=off ;;
            *) radio=unknown ;;
        esac
        if [[ "$state" == none && "$radio" == on ]]; then
            ((stable+=1))
            if ((stable == 2)); then
                printf 'Android release media offline: %s airplane=on default=none\n' "$stage"
                return 0
            fi
        else
            stable=0
        fi
        sleep 1
    done
    printf 'Android release media: offline state not confirmed (%s airplane=%s default=%s)\n' \
        "$stage" "$radio" "$state" >&2
    return 1
}
if [[ "$release_rehearsal" == true ]]; then
    prepare_release_media_offline before-install
else
    a shell cmd connectivity airplane-mode enable
    a shell svc wifi disable
    a shell svc data disable
fi
a install "$apk"
if [[ -n "$test_apk" ]]; then
    a install -t "$test_apk"
    component=de.simpleoffice4me.android.test/de.simpleoffice4me.android.AndroidPiperAcceptance
else
    component=de.simpleoffice4me.pipersmoke/.PiperAcceptance
fi
a shell input keyevent KEYCODE_WAKEUP
a shell wm dismiss-keyguard
if [[ "$release_rehearsal" == true ]]; then prepare_release_media_offline piper; fi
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
        local package=$1 component=$2 marker=$3 stage=$4
        shift 4
        a uninstall de.simpleoffice4me.android.test
        a install -t "$package"
        prepare_release_media_offline "$stage"
        timeout 180 "$adb" -s "$serial" shell am instrument -w -r -e disposable yes "$@" \
            "de.simpleoffice4me.android.test/de.simpleoffice4me.android.$component" |
            tr -d '\r' | tee "$ANDROID_USER_HOME/acceptance-extra.log"
        grep -Fxq "INSTRUMENTATION_RESULT: $marker" "$ANDROID_USER_HOME/acceptance-extra.log"
        awk '/^INSTRUMENTATION_CODE: / { codes++; result = $2 }
             END { exit !(codes == 1 && result == "-1") }' "$ANDROID_USER_HOME/acceptance-extra.log"
    }
    run_exact_instrumentation "$ffmpeg_test_apk" ManagedContactsProviderAcceptance \
        'simpleoffice_ffmpeg_apk=pass' ffmpeg -e ffmpeg yes
    run_exact_instrumentation "$pdf_test_apk" AndroidPdfOcrAcceptance \
        'simpleoffice_pdf_ocr_android=pass' pdf
fi

#!/usr/bin/env bash
# Test a single staged debug APK with two different CI instrumentation packages.
set -euo pipefail

[[ ${GITHUB_ACTIONS:-} == true && -d ${RUNNER_TEMP:-} && $# == 4 ]] || {
    echo 'Usage on disposable CI: APK FFMPEG_TEST_APK PIPER_TEST_APK EXPECTED_SHA256' >&2
    exit 64
}
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
apk=$(realpath -- "$1")
ffmpeg_test_apk=$(realpath -- "$2")
piper_test_apk=$(realpath -- "$3")
expected=$4
[[ "$expected" =~ ^[0-9a-f]{64}$ ]]
[[ -f "$apk" && -f "$ffmpeg_test_apk" && -f "$piper_test_apk" ]]
[[ "$apk" != "$ffmpeg_test_apk" && "$apk" != "$piper_test_apk" && "$ffmpeg_test_apk" != "$piper_test_apk" ]]
check_apk() {
    local receipt
    receipt=$(sha256sum -- "$apk")
    [[ ${receipt%% *} == "$expected" ]] || {
        echo 'The staged Android app APK no longer matches the expected SHA-256.' >&2
        return 1
    }
}
check_apk
printf 'Joint Android acceptance APK SHA-256: %s\n' "$expected"
media_log=$(mktemp "$RUNNER_TEMP/simpleoffice-joint-media.XXXXXXXX")
trap 'rm -f -- "$media_log"' EXIT
SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_OCR=true SIMPLEOFFICE_ANDROID_FFMPEG_TEST_APK="$ffmpeg_test_apk" \
    bash "$root/tools/run_android_nfc_fallback_acceptance.sh" "$apk" | tee "$media_log"
grep -Fxq 'simpleoffice_android_native_photo_ocr_offline=pass' "$media_log"
grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_ffmpeg_apk=pass' "$media_log"
check_apk
bash "$root/tools/run_android_piper_acceptance.sh" "$apk" "$piper_test_apk"
check_apk
printf 'Joint Android acceptance verified the same APK: %s\n' "$expected"

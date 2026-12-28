#!/usr/bin/env bash
# Explicit local serial: fresh AVD and manually disable NFC before running.
# CI without a serial provisions a clean, disposable Android 15 AVD.
set -euo pipefail

apk=${1:?path to the debug APK required}
serial=${2:-}
motion=${3:-}
[[ -z "$motion" || "$motion" == "--motion" ]] || { echo 'Unknown emulator acceptance mode.' >&2; exit 2; }
test -f "$apk"
staged_only="${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER_ONLY:-}"
staged_folder="${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FOLDER_PICKER:-}"
if [[ "$staged_only" == true ]]; then
  [[ "${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER:-}" == true && -z "$motion" \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_FOLDER_PICKER:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_ACOUSTIC_MEDIA:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_CONTENT_INSETS:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_OCR:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_CAPTURE:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_PDF_READER:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_DEVICE_SOURCE_DIALOGS:-}" != true \
      && -z "${SIMPLEOFFICE_ANDROID_FFMPEG_TEST_APK:-}${SIMPLEOFFICE_ANDROID_PDF_OCR_TEST_APK:-}${SIMPLEOFFICE_ANDROID_CONTACT_PREVIEW_TEST_APK:-}${SIMPLEOFFICE_ANDROID_CALENDAR_ROUNDTRIP_TEST_APK:-}" ]] || {
    echo 'Dedicated staged-file acceptance cannot share other emulator fixtures.' >&2; exit 2;
  }
fi
if [[ "$staged_folder" == true ]]; then
  [[ "$staged_only" != true && "${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER:-}" != true && -z "$motion" \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_FOLDER_PICKER:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_ACOUSTIC_MEDIA:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_CONTENT_INSETS:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_OCR:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_CAPTURE:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_PDF_READER:-}" != true \
      && "${SIMPLEOFFICE_ANDROID_VERIFY_DEVICE_SOURCE_DIALOGS:-}" != true \
      && -z "${SIMPLEOFFICE_ANDROID_FFMPEG_TEST_APK:-}${SIMPLEOFFICE_ANDROID_BOOTSTRAP_INSETS_TEST_APK:-}${SIMPLEOFFICE_ANDROID_PDF_OCR_TEST_APK:-}${SIMPLEOFFICE_ANDROID_CONTACT_PREVIEW_TEST_APK:-}${SIMPLEOFFICE_ANDROID_CALENDAR_ROUNDTRIP_TEST_APK:-}" ]] || {
    echo 'Dedicated staged-folder acceptance cannot share other emulator fixtures.' >&2; exit 2;
  }
fi
if [[ "$staged_folder" == true || "${SIMPLEOFFICE_ANDROID_VERIFY_FOLDER_PICKER:-}" == true || "${SIMPLEOFFICE_ANDROID_VERIFY_ACOUSTIC_MEDIA:-}" == true || "${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER:-}" == true ]]; then
  [[ -z "$serial" && "${GITHUB_ACTIONS:-}" == true ]] || {
    echo "Native Files fixtures require a newly provisioned disposable CI emulator." >&2; exit 2;
  }
fi
ffmpeg_apk=${SIMPLEOFFICE_ANDROID_FFMPEG_TEST_APK:-}
if [[ -n "$ffmpeg_apk" ]]; then
  test -f "$ffmpeg_apk"
  [[ -z "$serial" && "${GITHUB_ACTIONS:-}" == true ]] || {
    echo 'FFmpeg needs a newly provisioned disposable CI emulator.' >&2; exit 2;
  }
fi
bootstrap_insets_apk=${SIMPLEOFFICE_ANDROID_BOOTSTRAP_INSETS_TEST_APK:-}
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_CONTENT_INSETS:-}" == true ]]; then
  [[ -n "$bootstrap_insets_apk" && -f "$bootstrap_insets_apk" ]] || {
    echo 'Bootstrap instrumentation APK required.' >&2; exit 2;
  }
  [[ -z "$serial" && "${GITHUB_ACTIONS:-}" == true ]] || {
    echo 'Bootstrap geometry requires a newly provisioned disposable CI emulator.' >&2; exit 2;
  }
fi
pdf_ocr_apk=${SIMPLEOFFICE_ANDROID_PDF_OCR_TEST_APK:-}
if [[ -n "$pdf_ocr_apk" ]]; then test -f "$pdf_ocr_apk"; fi
contact_preview_apk=${SIMPLEOFFICE_ANDROID_CONTACT_PREVIEW_TEST_APK:-}
if [[ -n "$contact_preview_apk" ]]; then
  test -f "$contact_preview_apk"
  [[ -z "$serial" && "${GITHUB_ACTIONS:-}" == true ]] || {
    echo 'Contact preview fixtures require a newly provisioned disposable CI emulator.' >&2; exit 2;
  }
fi
calendar_roundtrip_apk=${SIMPLEOFFICE_ANDROID_CALENDAR_ROUNDTRIP_TEST_APK:-}
if [[ -n "$calendar_roundtrip_apk" ]]; then
  test -f "$calendar_roundtrip_apk"
  [[ -z "$contact_preview_apk" && -z "$serial" && "${GITHUB_ACTIONS:-}" == true ]] || {
    echo 'Calendar roundtrip requires a separate, newly provisioned disposable CI emulator.' >&2; exit 2;
  }
fi
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
if [[ -n "$sdk" ]]; then export PATH="$sdk/platform-tools:$PATH"; fi

if [[ -z "$serial" ]]; then
  if [[ "${GITHUB_ACTIONS:-}" != true || ! -c /dev/kvm ]]; then
    echo 'Specify a fresh disposable emulator serial outside CI.' >&2
    exit 2
  fi
  test -n "${sdk:?Android SDK required}"
  image='system-images;android-35;google_apis;x86_64'
  port=5564
  avd='simpleoffice-nfc-fallback'
  if [[ "$staged_only" == true ]]; then
    port=5566
    avd='simpleoffice-staged-file-picker'
  elif [[ "$staged_folder" == true ]]; then
    port=5574
    avd='simpleoffice-staged-folder-picker'
  fi
  serial="emulator-$port"
  if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
    sudo chown "$(id -u):$(id -g)" /dev/kvm
  fi
  # Retry only the known unreadable SDK archive before starting the AVD.
  sdk_log=$(mktemp "${RUNNER_TEMP:?}/sdk-install.XXXXXXXX")
  if timeout 480 "$sdk/cmdline-tools/latest/bin/sdkmanager" 'platform-tools' 'emulator' "$image" 2>&1 | tee "$sdk_log"; then
    rm -f -- "$sdk_log"
  else
    sdk_status=$?
    if ! grep -Fq 'Google APIs Intel x86_64 Atom System Image: Error on ZipFile unknown archive.' "$sdk_log"; then
      rm -f -- "$sdk_log"
      exit "$sdk_status"
    fi
    rm -f -- "$sdk_log"
    echo 'Retrying the same Android SDK system-image installation once after an unreadable archive.' >&2
    timeout 240 "$sdk/cmdline-tools/latest/bin/sdkmanager" 'platform-tools' 'emulator' "$image"
  fi
  timeout 30 adb start-server
  export ANDROID_USER_HOME
  ANDROID_USER_HOME="$(mktemp -d "${RUNNER_TEMP:?}/nfc-android.XXXXXX")"
  export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
  mkdir -p "$ANDROID_AVD_HOME"
  printf 'no\n' | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd \
    -n "$avd" -k "$image" -p "$ANDROID_AVD_HOME/$avd.avd"
  test -s "$ANDROID_AVD_HOME/$avd.ini"
  "$sdk/emulator/emulator" -list-avds | grep -Fx "$avd"
  "$sdk/emulator/emulator" -avd "$avd" -port "$port" -no-window -no-audio -no-boot-anim \
    -no-snapshot -wipe-data -gpu swiftshader_indirect >"$ANDROID_USER_HOME/device.log" 2>&1 &
  emulator_pid=$!
  trap 'kill "$emulator_pid" 2>/dev/null || true' EXIT
fi

[[ "$serial" =~ ^emulator-[0-9]+$ ]] || { echo 'Only disposable emulator serials are accepted.' >&2; exit 2; }
command -v adb >/dev/null || { echo 'Android platform-tools adb is required.' >&2; exit 2; }
tadb() { timeout 45 adb -s "$serial" "$@"; }
booted=false
for ((i=0; i<60; i++)); do
  if [[ -n "${emulator_pid:-}" ]] && ! kill -0 "$emulator_pid" 2>/dev/null; then
    echo 'Emulator exited before boot.' >&2; exit 2
  fi
  if [[ "$(timeout 5 adb -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]]; then
    booted=true; break
  fi
  sleep 3
done
[[ "$booted" == true ]] || { echo 'Emulator failed to boot.' >&2; exit 2; }
hardware="$(tadb shell getprop ro.hardware | tr -d '\r')"
[[ "$hardware" == ranchu || "$hardware" == goldfish ]] || { echo 'Not an Android emulator.' >&2; exit 2; }
if [[ -n "${emulator_pid:-}" ]]; then
  target="$(tadb shell getprop ro.boot.qemu.avd_name | tr -d '\r')"
  [[ "$target" == "$avd" ]] || { echo 'The connected emulator is not the new test AVD.' >&2; exit 2; }
fi
abis="$(tadb shell getprop ro.product.cpu.abilist | tr -d '\r')"
[[ ",$abis," == *,arm64-v8a,* ]] || { echo 'Emulator cannot run the ARM64 APK.' >&2; exit 2; }
installed="$(tadb shell pm list packages de.simpleoffice4me.android | tr -d '\r')"
[[ -z "$installed" ]] || { echo 'Use a fresh emulator with no SimpleOffice data.' >&2; exit 2; }
tadb install "$apk"
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_CONTENT_INSETS:-}" == true ]]; then
  [[ -n "${emulator_pid:-}" && "${GITHUB_ACTIONS:-}" == true && "$target" == "$avd" ]] || {
    echo 'Refused: only the newly provisioned disposable CI AVD may be reset.' >&2; exit 2;
  }
  # The native observer arms itself before the production Activity launches.
  # Reset only the fresh CI APK's private fixture before ordinary cold start;
  # no contact/calendar/provider fixture has been installed or seeded yet.
  tadb shell svc power stayon true
  tadb shell settings put system screen_off_timeout 1800000
  tadb shell input keyevent KEYCODE_WAKEUP
  tadb shell wm dismiss-keyguard
  if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_OCR:-}" == true ]]; then
    tadb shell cmd connectivity airplane-mode enable
    tadb shell svc wifi disable
    tadb shell svc data disable
    [[ "$(tadb shell settings get global airplane_mode_on | tr -d '\r')" == 1 ]]
  fi
  tadb install -t "$bootstrap_insets_apk"
  bootstrap_runner=de.simpleoffice4me.android.test/de.simpleoffice4me.android.ManagedContactsProviderAcceptance
  registered="$(tadb shell pm list instrumentation de.simpleoffice4me.android | tr -d '\r')"
  grep -Fxq "instrumentation:$bootstrap_runner (target=de.simpleoffice4me.android)" <<<"$registered"
  result="$(timeout 90 adb -s "$serial" shell am instrument -w -r -e disposable yes \
    -e bootstrap_insets yes "$bootstrap_runner" | tr -d '\r')"
  # Fixed markers and native synthetic geometry only, never raw logs.
  printf '%s\n' "$result" | grep -E '^INSTRUMENTATION_RESULT: (simpleoffice_android_bootstrap_(insets|safe|status|progress)|bootstrap_diagnostic|failure_type)='
  grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_android_bootstrap_insets=pass' <<<"$result"
  grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"
  tadb shell am force-stop de.simpleoffice4me.android
  [[ "$(tadb shell pm clear de.simpleoffice4me.android | tr -d '\r')" == Success ]]
  tadb uninstall de.simpleoffice4me.android.test
fi
if [[ -n "$contact_preview_apk" ]]; then
  tadb install -t "$contact_preview_apk"
  bash tools/run_android_contact_roundtrip_fixture.sh "$serial" seed
  for permission in READ_CONTACTS WRITE_CONTACTS; do
    tadb shell pm revoke de.simpleoffice4me.android "android.permission.$permission"
    tadb shell pm clear-permission-flags de.simpleoffice4me.android "android.permission.$permission" user-set user-fixed
  done
fi
if [[ -n "$calendar_roundtrip_apk" ]]; then
  calendar_day=$(python -c 'from datetime import datetime, timedelta, timezone; print(datetime.now(timezone.utc).date() + timedelta(days=3))')
  tadb install -t "$calendar_roundtrip_apk"
  bash tools/run_android_calendar_roundtrip_fixture.sh "$serial" seed "$calendar_day"
fi
tadb shell run-as de.simpleoffice4me.android mkdir -p shared_prefs
tadb shell -T "run-as de.simpleoffice4me.android sh -c 'umask 077; cat > shared_prefs/simpleoffice-android-identity.xml'" <<'XML'
<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<map>
    <boolean name="identity-ready" value="true" />
    <string name="google-email"></string>
</map>
XML
if [[ -n "${emulator_pid:-}" ]]; then
  features="$(tadb shell pm list features | tr -d '\r')"
  if grep -Fxq 'feature:android.hardware.nfc' <<<"$features"; then
    tadb shell svc nfc disable
  fi
fi
tadb shell svc power stayon true
tadb shell settings put system screen_off_timeout 1800000
tadb shell input keyevent KEYCODE_WAKEUP
tadb shell wm dismiss-keyguard
extra=()
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_PDF_READER:-}" == true ]]; then extra+=(--pdf-reader); fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_OCR:-}" == true ]]; then extra+=(--photo-ocr); fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_PHOTO_CAPTURE:-}" == true ]]; then extra+=(--photo-capture); fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_CONTENT_INSETS:-}" == true ]]; then extra+=(--content-insets); fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_DEVICE_SOURCE_DIALOGS:-}" == true ]]; then extra+=(--device-source-dialogs); fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_FOLDER_PICKER:-}" == true ]]; then extra+=(--folder-picker); fi
if [[ "$staged_only" == true ]]; then
  extra+=(--staged-file-picker-only)
elif [[ "${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER:-}" == true ]]; then
  extra+=(--staged-file-picker)
fi
if [[ "$staged_folder" == true ]]; then extra+=(--staged-folder-picker); fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_ACOUSTIC_MEDIA:-}" == true ]]; then extra+=(--acoustic-media); fi
if [[ -n "$contact_preview_apk" ]]; then extra+=(--contact-preview); fi
if [[ -n "$calendar_roundtrip_apk" ]]; then extra+=(--calendar-roundtrip-day "$calendar_day"); fi
acceptance_timeout=400
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_ACOUSTIC_MEDIA:-}" == true ]]; then acceptance_timeout=500; fi
if [[ -n "$calendar_roundtrip_apk" || -n "$contact_preview_apk" ]]; then acceptance_timeout=680; fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_STAGED_FILE_PICKER:-}" == true ]]; then
  acceptance_timeout=900
  # Only the just-validated disposable AVD can enable failure diagnostics.
  if [[ "${GITHUB_ACTIONS:-}" == true && -n "${emulator_pid:-}" && "$target" == "$avd" ]]; then
    export SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_PID="$emulator_pid"
    export SIMPLEOFFICE_ANDROID_STAGED_DIAGNOSTIC_SERIAL="$serial"
  fi
fi
if [[ "$staged_folder" == true ]]; then
  acceptance_timeout=900
  [[ "${GITHUB_ACTIONS:-}" == true && -n "${emulator_pid:-}" && "$target" == "$avd" && "$serial" == emulator-5574 ]] && kill -0 "$emulator_pid" || {
    echo 'Refused: only the freshly provisioned staged-folder AVD is accepted.' >&2; exit 2;
  }
  export SIMPLEOFFICE_ANDROID_STAGED_FOLDER_SERIAL="$serial"
fi
timeout "$acceptance_timeout" python -m tools.android_nfc_fallback_acceptance --serial "$serial" "${extra[@]}"
if [[ -n "$calendar_roundtrip_apk" ]]; then
  tadb uninstall de.simpleoffice4me.android.test
fi
if [[ -n "$contact_preview_apk" ]]; then
  tadb uninstall de.simpleoffice4me.android.test
fi

if [[ "$motion" == "--motion" ]]; then
  if timeout 240 python -m tools.android_motion_acceptance --serial "$serial"; then
    :
  else
    result=$?
    # Only fixed diagnostic codes from the disposable emulator may enter the CI log.
    tadb logcat -d -s -v raw SimpleOfficeMotion:D '*:S' 2>/dev/null \
      | tr -d '\r' \
      | grep -Ex 'cookie_missing|cookie_changed|preflight_(ok|redirect|denied|unexpected|io|recheck)|sample_ready' \
      | tail -n 12 || true
    exit "$result"
  fi
fi

if [[ -n "$pdf_ocr_apk" ]]; then
  pdf_runner=de.simpleoffice4me.android.test/de.simpleoffice4me.android.AndroidPdfOcrAcceptance
  tadb install -t "$pdf_ocr_apk"
  registered="$(tadb shell pm list instrumentation de.simpleoffice4me.android | tr -d '\r')"
  if ! grep -Fxq "instrumentation:$pdf_runner (target=de.simpleoffice4me.android)" <<<"$registered"; then
    echo "PDF OCR acceptance runner is not registered in the installed test APK" >&2
    exit 1
  fi
  tadb shell cmd connectivity airplane-mode enable
  tadb shell svc wifi disable
  tadb shell svc data disable
  result="$(timeout 150 adb -s "$serial" shell am instrument -w -r -e disposable yes \
    "$pdf_runner" | tr -d '\r')"
  printf '%s\n' "$result"
  grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_pdf_ocr_android=pass' <<<"$result"
  grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"
fi

if [[ -n "$ffmpeg_apk" ]]; then
  runner=de.simpleoffice4me.android.test/de.simpleoffice4me.android.ManagedContactsProviderAcceptance
  tadb install -t "$ffmpeg_apk"
  tadb shell cmd connectivity airplane-mode enable
  tadb shell svc wifi disable
  tadb shell svc data disable
  result="$(timeout 110 adb -s "$serial" shell am instrument -w -r -e disposable yes -e ffmpeg yes \
    "$runner" | tr -d '\r')"
  printf '%s\n' "$result"
  grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_ffmpeg_apk=pass' <<<"$result"
  grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"
fi

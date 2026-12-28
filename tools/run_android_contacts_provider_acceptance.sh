#!/usr/bin/env bash
# In CI, provision a new emulator. Otherwise accept only an explicitly selected
# fresh emulator; the test APK never accesses a production Android installation.
set -euo pipefail

apk=${1:?path to the debug APK required}
test_apk=${2:?path to the instrumentation APK required}
serial=${3:-}
sftp_acceptance=${SIMPLEOFFICE_ANDROID_SFTP_ACCEPTANCE:-0}
peer_clock_acceptance=${SIMPLEOFFICE_ANDROID_PEER_CLOCK_ACCEPTANCE:-0}
if [[ "$sftp_acceptance" == 1 && "$peer_clock_acceptance" == 1 ]]; then
  echo 'Choose only one independent APK scenario.' >&2
  exit 2
fi
test -f "$apk"
test -f "$test_apk"
if [[ "$sftp_acceptance" == 1 ]]; then
  fixture="$(dirname -- "${BASH_SOURCE[0]}")/../tests/test_android_sftp_integration.py"
  if ! cmp -s "$fixture" <(unzip -p "$test_apk" assets/test_android_sftp_integration.py 2>/dev/null); then
    echo 'Instrumentation APK is missing the exact repository SFTP fixture.' >&2
    exit 2
  fi
fi

if [[ "$peer_clock_acceptance" == 1 ]]; then
  fixture="$(dirname -- "${BASH_SOURCE[0]}")/../android/apk/app/src/androidTest/assets/peer_clock_acceptance.py"
  if ! cmp -s "$fixture" <(unzip -p "$test_apk" assets/peer_clock_acceptance.py 2>/dev/null); then
    echo 'Instrumentation APK is missing the exact repository peer clock fixture.' >&2
    exit 2
  fi
fi

sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}"
adb_bin=""
if [[ -n "$sdk" ]]; then
  adb_bin="$sdk/platform-tools/adb"
fi

if [[ -z "$serial" ]]; then
  if [[ "${GITHUB_ACTIONS:-}" != true || ! -c /dev/kvm ]]; then
    echo 'Use a fresh disposable AVD and specify its emulator-NNNN serial.' >&2
    exit 2
  fi
  test -n "${sdk:?Android SDK not installed}"
  image='system-images;android-30;google_apis;x86_64'
  avd='simpleoffice-provider-acceptance'
  serial=emulator-5560
  if [[ "$sftp_acceptance" == 1 ]]; then
    # The API 30 ARM translator raised SIGILL before the bundled backend
    # started. The real APK already runs its WebView/backend checks on API 35.
    # Keep provider tests on API 30; don't change the app's minimum SDK.
    image='system-images;android-35;google_apis;x86_64'
    avd='simpleoffice-sftp-acceptance'
    serial=emulator-5566
  elif [[ "$peer_clock_acceptance" == 1 ]]; then
    image='system-images;android-35;google_apis;x86_64'
    avd='simpleoffice-clock-acceptance'
    serial=emulator-5568
  fi
  if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
    sudo chown "$(id -u):$(id -g)" /dev/kvm
  fi
  timeout 480 "$sdk/cmdline-tools/latest/bin/sdkmanager" 'platform-tools' 'emulator' "$image"
  test -x "$adb_bin" || { echo 'SDK platform-tools installed without usable adb' >&2; exit 2; }
  timeout 30 "$adb_bin" start-server
  # The CLI and emulator may look at different homes on CI unless both are set.
  export ANDROID_USER_HOME
  ANDROID_USER_HOME="$(mktemp -d "${RUNNER_TEMP:?}/contacts-android.XXXXXX")"
  export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
  mkdir -p "$ANDROID_AVD_HOME"
  printf 'no\n' | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd \
    -n "$avd" -k "$image" -p "$ANDROID_AVD_HOME/$avd.avd"
  if ! test -s "$ANDROID_AVD_HOME/$avd.ini" ||
     ! "$sdk/emulator/emulator" -list-avds | grep -Fx "$avd"; then
    echo 'The newly created AVD is not visible to the emulator' >&2
    exit 2
  fi
  emulator_log="$ANDROID_USER_HOME/emulator.log"
  "$sdk/emulator/emulator" -avd "$avd" -port "${serial#emulator-}" -no-window -no-audio -no-boot-anim \
    -no-snapshot -wipe-data -gpu swiftshader_indirect >"$emulator_log" 2>&1 &
  emulator_pid=$!
  trap 'status=$?; kill "$emulator_pid" 2>/dev/null || true; if ((status != 0)); then tail -n 60 "$emulator_log" >&2; fi' EXIT
fi

[[ "$serial" =~ ^emulator-[0-9]+$ ]] || { echo 'Not an Android emulator serial' >&2; exit 2; }
if [[ ! -x "$adb_bin" ]]; then
  adb_bin="$(command -v adb)" || { echo 'adb is missing from the Android SDK and PATH' >&2; exit 2; }
fi
adb_for_test() { timeout 120 "$adb_bin" -s "$serial" "$@"; }
booted=false
for ((i=0; i<60; i++)); do
  if [[ -n "${emulator_pid:-}" ]] && ! kill -0 "$emulator_pid" 2>/dev/null; then
    echo 'Emulator process exited before Android boot' >&2
    exit 2
  fi
  if [[ "$(timeout 5 "$adb_bin" -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]]; then
    booted=true
    break
  fi
  sleep 3
done
[[ "$booted" == true ]] || { echo 'Emulator did not complete Android boot' >&2; exit 2; }
hardware="$(adb_for_test shell getprop ro.hardware | tr -d '\r')"
[[ "$hardware" == ranchu || "$hardware" == goldfish ]] || { echo 'Not a disposable Android AVD' >&2; exit 2; }
if [[ ( "$sftp_acceptance" == 1 || "$peer_clock_acceptance" == 1 ) && -n "${emulator_pid:-}" ]]; then
  target="$(adb_for_test shell getprop ro.boot.qemu.avd_name | tr -d '\r')"
  [[ "$target" == "$avd" ]] || { echo 'Not the newly created APK acceptance AVD' >&2; exit 2; }
fi
abis="$(adb_for_test shell getprop ro.product.cpu.abilist | tr -d '\r')"
[[ ",$abis," == *,arm64-v8a,* ]] || { echo 'Emulator does not support the APK ARM64 ABI' >&2; exit 2; }
installed="$(adb_for_test shell pm list packages de.simpleoffice4me.android | tr -d '\r')"
[[ -z "$installed" ]] || { echo 'Use a fresh AVD without SimpleOffice already installed' >&2; exit 2; }
adb_for_test install "$apk"
adb_for_test install -t "$test_apk"
extra=()
instrumentation_timeout=120
if [[ "$sftp_acceptance" == 1 ]]; then
  extra=(-e sftp yes)
  # Cold ARM64 translation can spend nearly two minutes opening the
  # ordinary APK, before the independent lifecycle and transfer checks.
  # Keep a process deadline; do not retry an incomplete instrumentation run.
  instrumentation_timeout=360
  adb_for_test shell input keyevent KEYCODE_WAKEUP
  adb_for_test shell wm dismiss-keyguard
elif [[ "$peer_clock_acceptance" == 1 ]]; then
  extra=(-e peer_clock yes)
  instrumentation_timeout=330
  adb_for_test shell input keyevent KEYCODE_WAKEUP
  adb_for_test shell wm dismiss-keyguard
  adb_for_test shell cmd connectivity airplane-mode enable
  adb_for_test shell svc wifi disable
  adb_for_test shell svc data disable
else
  if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_AUDIO_RTP:-}" == true ]]; then
    extra+=(-e audio_rtp yes)
  fi
  if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_AUDIO_PROTECTED:-}" == true ]]; then
    extra+=(-e audio_protected yes)
  fi
  if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_SAF:-}" == true ]]; then
    extra+=(-e saf yes)
  fi
fi
instrumentation_status=0
result="$(timeout "$instrumentation_timeout" "$adb_bin" -s "$serial" shell am instrument -w -r -e disposable yes "${extra[@]}" \
  de.simpleoffice4me.android.test/de.simpleoffice4me.android.ManagedContactsProviderAcceptance | tr -d '\r')" || instrumentation_status=$?
printf '%s\n' "$result"
if [[ "$sftp_acceptance" == 1 ]]; then
  if [[ "$instrumentation_status" == 0 ]] &&
      grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_sftp_apk=pass' <<<"$result" &&
      grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"; then
    exit 0
  fi
  if [[ "$instrumentation_status" == 124 ]]; then
    printf 'SFTP acceptance instrumentation exceeded the %ss deadline.\n' "$instrumentation_timeout" >&2
  fi
  # The AVD is fresh and uses only synthetic data. Report test milestones and
  # the crash buffer, not the general application/HTTP log or emulator state.
  echo 'SFTP acceptance milestones:'
  adb_for_test logcat -b main -d -s 'SftpApkAcceptance:I' '*:S' | tail -n 25 || true
  echo 'App launcher milestones:'
  adb_for_test logcat -b main -d -s 'SO4MEStartup:I' '*:S' |
    grep -Eo '(launcher-created|python-ready|before-python-start|python-start-returned|http-ready|bootstrap-failed|open-navigation|navigation-created)$' |
    tail -n 16 || true
  echo 'Bundled backend startup milestones:'
  adb_for_test logcat -b main -d -s 'python.stdout:I' '*:S' |
    grep -Eo 'SO4ME_PY_START (python-entry|environment-ready|symbols-ready|rust-ready|flask-imported|routes-ready|backend-listening)\b' |
    tail -n 12 || true
  echo 'SFTP acceptance Android crash buffer:'
  adb_for_test logcat -b crash -d -t 90 || true
  exit 1
fi
[[ "$instrumentation_status" == 0 ]] || exit "$instrumentation_status"
if [[ "$peer_clock_acceptance" == 1 ]]; then
  if grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_peer_clock_apk=pass' <<<"$result" &&
      grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"; then
    exit 0
  fi
  echo 'Missing peer clock APK acceptance result.' >&2
  exit 1
fi
require_acceptance() {
  local required=$1
  if grep -Fxq "$required" <<<"$result"; then return 0; fi
  printf 'Missing Android acceptance result: %s\n' "$required" >&2
  # Only stable provider/SQLite error tokens, never log lines or provider arguments.
  adb_for_test logcat -d -t 300 -v brief 'SQLiteLog:E' 'SQLiteDatabase:E' 'CalendarProvider2:E' '*:S' |
    grep -Eo 'SQLite[A-Za-z]*Exception|SQLITE_[A-Z0-9_]+' >&2 || true
  return 1
}
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_contacts_provider=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_contacts_bulk_resume=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_contacts_birthday_clear=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_calendar_provider=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_photo_provider=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_contacts_import_provider=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_contacts_local_additions=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_calendar_import_provider=pass'
require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_calendar_import_protocol=pass'
require_acceptance 'INSTRUMENTATION_CODE: -1'
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_AUDIO_RTP:-}" == true ]]; then
  require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_audio_rtp_restart=pass'
fi
if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_AUDIO_PROTECTED:-}" == true ]]; then
  require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_audio_protected_policy_pcm=pass'
fi

if [[ "${SIMPLEOFFICE_ANDROID_VERIFY_SAF:-}" == true ]]; then
  require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_folder_saf_timestamps=pass'
  require_acceptance 'INSTRUMENTATION_RESULT: simpleoffice_android_staged_folder_contract=pass'
fi

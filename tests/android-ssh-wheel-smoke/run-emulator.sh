#!/usr/bin/env bash
# Use only a newly created disposable CI emulator. Never attach a real phone.
set -euo pipefail
apk="$(realpath -e -- "${1:?pass the test APK}")"
[[ "${GITHUB_ACTIONS:-}" == true && -c /dev/kvm ]]
sdk="${ANDROID_HOME:?Android SDK is required}"
adb="$sdk/platform-tools/adb"
sdkmanager="$sdk/cmdline-tools/latest/bin/sdkmanager"
image='system-images;android-30;google_apis;x86_64'
if [[ ! -r /dev/kvm || ! -w /dev/kvm ]]; then
  sudo chown "$(id -u):$(id -g)" /dev/kvm
fi
timeout 480 "$sdkmanager" 'platform-tools' 'emulator' "$image"
export ANDROID_USER_HOME
ANDROID_USER_HOME="$(mktemp -d "${RUNNER_TEMP:?}/ssh-android.XXXXXX")"
export ANDROID_AVD_HOME="$ANDROID_USER_HOME/avd"
mkdir -p "$ANDROID_AVD_HOME"
name='simpleoffice-ssh-wheels'
serial=emulator-5564
printf 'no\n' | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd \
  -n "$name" -k "$image" -p "$ANDROID_AVD_HOME/$name.avd"
timeout 20 "$adb" start-server
log="$ANDROID_USER_HOME/emulator.log"
"$sdk/emulator/emulator" -avd "$name" -port 5564 -no-window -no-audio -no-snapshot \
  -wipe-data -no-boot-anim -gpu swiftshader_indirect >"$log" 2>&1 &
emu=$!
trap 'status=$?; kill "$emu" 2>/dev/null || true; if ((status != 0)); then tail -n 60 "$log" >&2; fi' EXIT
invoke() { timeout 120 "$adb" -s "$serial" "$@"; }
booted=false
for ((i=0;i<60;i++)); do
  kill -0 "$emu"
  if [[ "$(timeout 5 "$adb" -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]]; then
    booted=true
    break
  fi
  sleep 3
done
[[ "$booted" == true ]]
abis="$(invoke shell getprop ro.product.cpu.abilist | tr -d '\r')"
[[ ",$abis," == *,arm64-v8a,* ]]
[[ -z "$(invoke shell pm list packages de.simpleoffice4me.sshsmoke | tr -d '\r')" ]]
invoke install "$apk"
result="$(invoke shell am instrument -w -r -e disposable yes \
  de.simpleoffice4me.sshsmoke/de.simpleoffice4me.sshsmoke.WheelAcceptance | tr -d '\r')"
printf '%s\n' "$result"
grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_ssh_wheels=pass' <<<"$result"
grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"

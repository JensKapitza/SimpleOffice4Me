#!/usr/bin/env bash
# Independent read/write/readback for the synthetic contact on the fresh CI AVD only.
set -euo pipefail

[[ $# == 2 ]] || { echo "Usage: $0 emulator-PORT seed|verify-exported|mutate-android|verify-android-edited" >&2; exit 2; }
serial=$1
stage=$2
[[ "$serial" =~ ^emulator-[0-9]+$ && "${GITHUB_ACTIONS:-}" == true ]] || {
  echo "This contact fixture requires a disposable CI emulator" >&2; exit 2;
}
case "$stage" in
  seed|verify-exported|mutate-android|verify-android-edited) ;;
  *) echo "Invalid contact fixture stage" >&2; exit 2 ;;
esac
app=de.simpleoffice4me.android
runner=$app.test/$app.ManagedContactsProviderAcceptance
tadb() { timeout 15 adb -s "$serial" "$@"; }
hardware=$(tadb shell getprop ro.hardware | tr -d '\r')
avd=$(tadb shell getprop ro.boot.qemu.avd_name | tr -d '\r')
[[ "$hardware" == ranchu || "$hardware" == goldfish ]] || { echo "Not an Android emulator" >&2; exit 2; }
[[ "$avd" == simpleoffice-nfc-fallback ]] || { echo "Unexpected CI emulator profile" >&2; exit 2; }
registered=$(tadb shell pm list instrumentation "$app" | tr -d '\r')
grep -Fxq "instrumentation:$runner (target=$app)" <<<"$registered"

result=$(timeout 60 adb -s "$serial" shell am instrument -w -r -e disposable yes \
  -e contact_roundtrip_stage "$stage" "$runner" | tr -d '\r')
if ! grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_contacts_roundtrip_fixture=pass' <<<"$result" \
   || ! grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"; then
  printf 'Android synthetic contact fixture failed at %s\n' "$stage" >&2
  exit 1
fi
printf 'simpleoffice_contact_roundtrip_fixture_%s=pass\n' "$stage"

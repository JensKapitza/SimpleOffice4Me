#!/usr/bin/env bash
# Independent test data writer/readback for a fresh disposable emulator.
set -euo pipefail

[[ $# == 3 ]] || { echo "Usage: $0 emulator-PORT seed|verify-initial|verify-exported|mutate-android|verify-android-edited YYYY-MM-DD" >&2; exit 2; }
serial=$1
stage=$2
day=$3
[[ "$serial" =~ ^emulator-[0-9]+$ ]] || { echo "A disposable Android emulator is required" >&2; exit 2; }
case "$stage" in
  seed|verify-initial|verify-exported|mutate-android|verify-android-edited) ;;
  *) echo "Invalid fixture stage" >&2; exit 2 ;;
esac
[[ "$day" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || { echo "Invalid fixture date" >&2; exit 2; }

app=de.simpleoffice4me.android
runner=$app.test/$app.ManagedContactsProviderAcceptance
tadb() { timeout 15 adb -s "$serial" "$@"; }
hardware=$(tadb shell getprop ro.hardware | tr -d '\r')
[[ "$hardware" == ranchu || "$hardware" == goldfish ]] || { echo "Not an Android emulator" >&2; exit 2; }
registered=$(tadb shell pm list instrumentation "$app" | tr -d '\r')
grep -Fxq "instrumentation:$runner (target=$app)" <<<"$registered"

if ! result=$(timeout 60 adb -s "$serial" shell am instrument -w -r -e disposable yes \
  -e calendar_roundtrip_stage "$stage" -e calendar_roundtrip_date "$day" "$runner" | tr -d '\r'); then
  echo "Android synthetic calendar fixture command failed at $stage" >&2
  exit 1
fi
if ! grep -Fxq 'INSTRUMENTATION_RESULT: simpleoffice_calendar_roundtrip_fixture=pass' <<<"$result" \
   || ! grep -Fxq 'INSTRUMENTATION_CODE: -1' <<<"$result"; then
  reason=$(sed -nE 's/^INSTRUMENTATION_RESULT: simpleoffice_calendar_roundtrip_diagnostic=([A-Za-z0-9_]{1,60}:[A-Za-z0-9_]{1,60}:[0-9]{1,5}|CalendarFixtureFailure)$/\1/p' <<<"$result")
  if [[ -n "$reason" && "$reason" != *$'\n'* ]]; then
    printf 'Android synthetic calendar fixture failed at %s (%s)\n' "$stage" "$reason" >&2
  else
    printf 'Android synthetic calendar fixture failed at %s\n' "$stage" >&2
  fi
  exit 1
fi

if [[ "$stage" == seed ]]; then
  for permission in READ_CALENDAR WRITE_CALENDAR; do
    tadb shell pm revoke "$app" "android.permission.$permission"
    tadb shell pm clear-permission-flags "$app" "android.permission.$permission" user-set user-fixed
  done
fi
printf 'simpleoffice_calendar_roundtrip_fixture_%s=pass\n' "$stage"

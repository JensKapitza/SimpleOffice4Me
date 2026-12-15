#!/usr/bin/env bash
# Test Android executables on a fresh isolated x86_64 AVD, not a physical device.
set -euo pipefail
[[ $# == 1 && -x "$1/libffmpeg_tool.so" && -x "$1/libffprobe_tool.so" ]] || exit 64
payload=$(realpath "$1")
sdk="${ANDROID_SDK_ROOT:-${ANDROID_HOME:?Android SDK is required}}"
adb="$sdk/platform-tools/adb"
[[ -r /dev/kvm && -w /dev/kvm ]] || { echo 'Accessible KVM is required' >&2; exit 1; }
scratch=$(mktemp -d)
pid=
cleanup() {
  status=$?
  if [[ -n "$pid" ]]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi
  if ((status != 0)) && [[ -f "$scratch/emulator.log" ]]; then tail -n 30 "$scratch/emulator.log" >&2; fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
export ANDROID_AVD_HOME="$scratch/avd"
mkdir "$ANDROID_AVD_HOME"
image='system-images;android-35;google_apis;x86_64'
timeout 480 "$sdk/cmdline-tools/latest/bin/sdkmanager" 'platform-tools' emulator "$image"
printf 'no\n' | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd --name ffmpeg-ci --package "$image"
"$sdk/emulator/emulator" -avd ffmpeg-ci -port 5570 -no-window -no-audio -no-snapshot \
  -no-boot-anim -wipe-data -gpu swiftshader_indirect >"$scratch/emulator.log" 2>&1 &
pid=$!
serial=emulator-5570
d() { "$adb" -s "$serial" "$@"; }
timeout 120 "$adb" -s "$serial" wait-for-device
for ((i=0; i<120; i++)); do
  [[ "$(timeout 5 "$adb" -s "$serial" shell getprop sys.boot_completed | tr -d '\r')" == 1 ]] && break
  kill -0 "$pid"
  sleep 1
done
[[ "$(d shell getprop sys.boot_completed | tr -d '\r')" == 1 ]]
d push "$payload" /data/local/tmp/ffmpeg-ci
python3 - "$scratch" <<'PY'
import sys
import wave
from pathlib import Path
out = Path(sys.argv[1])
(out / "red.ppm").write_bytes(b"P6\n64 64\n255\n" + bytes((255, 0, 0)) * 4096)
with wave.open(str(out / "input.wav"), "wb") as stream:
    stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
    stream.writeframes(bytes(3200))
PY
d push "$scratch/red.ppm" /data/local/tmp/ffmpeg-ci/red.ppm
d push "$scratch/input.wav" /data/local/tmp/ffmpeg-ci/input.wav
d shell sh -s >"$scratch/probe.json" <<'ANDROID'
set -eu
cd /data/local/tmp/ffmpeg-ci
chmod 700 libffmpeg_tool.so libffprobe_tool.so
unset LD_LIBRARY_PATH
./libffmpeg_tool.so -v error -nostdin -loop 1 -framerate 10 -i red.ppm -t 0.4 -an -c:v mpeg4 sample.mp4
./libffprobe_tool.so -v error -select_streams v:0 -show_entries stream=codec_name,width,height -of json sample.mp4
./libffmpeg_tool.so -v error -nostdin -ss 0.1 -i sample.mp4 -an -frames:v 1 still.png
test -s still.png
./libffmpeg_tool.so -v error -nostdin -i input.wav -c:a pcm_s16le sample.wav
./libffprobe_tool.so -v error -select_streams a:0 -show_entries stream=codec_name,sample_rate -of json sample.wav > audio.json
ANDROID
d pull /data/local/tmp/ffmpeg-ci/still.png "$scratch/still.png"
d pull /data/local/tmp/ffmpeg-ci/audio.json "$scratch/audio.json"
python3 - "$scratch/still.png" "$scratch/probe.json" "$scratch/audio.json" <<'PY'
import json
import struct
import sys
from pathlib import Path
data = Path(sys.argv[1]).read_bytes()
assert data.startswith(b"\x89PNG\r\n\x1a\n")
assert data[12:16] == b"IHDR" and struct.unpack(">II", data[16:24]) == (64, 64)
probe = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
assert probe.get("streams") == [{"codec_name": "mpeg4", "width": 64, "height": 64}], probe
audio = json.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
assert audio.get("streams") == [{"codec_name": "pcm_s16le", "sample_rate": "16000"}], audio
print("simpleoffice_android_ffmpeg_local_preview=pass")
PY

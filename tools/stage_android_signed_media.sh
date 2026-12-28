#!/usr/bin/env bash
# Stage the ordinary signed Android release's native media before restoring its key.
# No fixture voice, signing operation or publication belongs in this helper.
set -euo pipefail

[[ "$#" == 0 && "${GITHUB_ACTIONS:-}" == true \
   && "${SIMPLEOFFICE_ANDROID_ABI:-}" == arm64-v8a \
   && "${SIMPLEOFFICE_ANDROID_DEVICE_SMS:-}" == 0 ]] || exit 64
[[ -z "${SIMPLEOFFICE_RELEASE_KEYSTORE:-}${SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD:-}${SIMPLEOFFICE_RELEASE_KEY_ALIAS:-}${SIMPLEOFFICE_RELEASE_KEY_PASSWORD:-}${ANDROID_RELEASE_KEYSTORE_BASE64:-}${ANDROID_RELEASE_KEYSTORE_PASSWORD:-}${ANDROID_RELEASE_KEY_PASSWORD:-}" ]] || exit 64
# The signing runner must consume the validated current-run dependency artifact,
# not a mutable test/build cache or a direct upstream download.
[[ -n "${SIMPLEOFFICE_ANDROID_PIPER_ONNX_RELEASE_INPUT:-}" \
   && -d "$SIMPLEOFFICE_ANDROID_PIPER_ONNX_RELEASE_INPUT" \
   && ! -L "$SIMPLEOFFICE_ANDROID_PIPER_ONNX_RELEASE_INPUT" \
   && -z "${SIMPLEOFFICE_ANDROID_PIPER_ONNX_TEST_CACHE:-}" ]] || exit 64
[[ -d "${RUNNER_TEMP:-}" && -f "${GITHUB_ENV:-}" ]] || exit 64
sdk="${ANDROID_HOME:-${ANDROID_SDK_ROOT:?Android SDK is required}}"
ndk="$sdk/ndk/30.0.16248370"
test -f "$ndk/build/cmake/android.toolchain.cmake"
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
umask 077
stage=$(mktemp -d "$RUNNER_TEMP/simpleoffice-signed-media.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
native="$stage/ffmpeg"
jni="$stage/ffmpeg-jni"
notice="$stage/ffmpeg-notice"
piper="$stage/piper"

bash tools/install_android_ffmpeg_patchelf.sh
bash tools/build_android_ffmpeg.sh "$ndk" arm64-v8a "$native"
mkdir -p "$jni" "$notice/android-ffmpeg"
bash tools/stage_android_ffmpeg_jnilibs.sh "$native" "$jni/arm64-v8a"
(cd "$native/source" && sha256sum --strict -c SHA256SUMS)
cp -- "$native/source/"{COPYING.LGPLv2.1,LICENSE.md,SHA256SUMS} "$notice/android-ffmpeg/"

bash tools/build_android_piper.sh "$piper" arm64-v8a
for item in "$jni/arm64-v8a/libffmpeg_tool.so" "$jni/arm64-v8a/libffprobe_tool.so" \
    "$piper/jni/arm64-v8a/libsimpleoffice_piper.so" "$piper/jni/arm64-v8a/libonnxruntime.so" \
    "$piper/assets/android-piper/espeak-data-v1.bundle" "$piper/piper-corresponding-source.tar.gz"; do
    test -s "$item"
done
[[ ! -e "$piper/fixture" ]]
# Export only paths; later jobs verify the signed APK and source evidence.
# A failure before this point cannot advertise a partially staged directory.
{
    printf 'SIMPLEOFFICE_ANDROID_FFMPEG_JNILIBS=%s\n' "$jni"
    printf 'SIMPLEOFFICE_ANDROID_FFMPEG_NOTICE=%s\n' "$notice"
    printf 'SIMPLEOFFICE_ANDROID_FFMPEG_SOURCE=%s\n' "$native/source"
    printf 'SIMPLEOFFICE_ANDROID_PIPER_STAGE=%s\n' "$piper"
} >> "$GITHUB_ENV"
trap - EXIT

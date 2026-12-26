#!/usr/bin/env bash
# Build/collection boundary for ordinary signed ARM64 native-media packages.
# The caller separately verifies the production certificate, package and version.
set -euo pipefail

[[ "$#" == 5 && ( "$1" == stage || "$1" == verify-staged || "$1" == verify ) ]] || exit 64
mode=$1
[[ ! -L "$2" && ! -L "$3" && ! -L "$5" ]] || exit 64
if [[ "$mode" != verify ]]; then
    [[ "${GITHUB_ACTIONS:-}" == true && "${SIMPLEOFFICE_ANDROID_ABI:-}" == arm64-v8a \
       && "${SIMPLEOFFICE_ANDROID_DEVICE_SMS:-}" == 0 && -d "${RUNNER_TEMP:-}" ]] || exit 64
fi
apk=$(realpath -- "$2")
directory=$(realpath -- "$3")
checkout=$(realpath -- "$4")
permissions=$(realpath -- "$5")
[[ -f "$apk" && -d "$directory" && -d "$checkout" && -s "$permissions" ]] || exit 64
[[ "${apk##*/}" =~ ^SimpleOffice4Me-Android-arm64-RELEASE-[0-9]{8}-[0-9]+\.apk$ ]] || exit 64
[[ "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ && "$(git -C "$checkout" rev-parse HEAD)" == "$GITHUB_SHA" ]] || exit 64
[[ -z "${SIMPLEOFFICE_RELEASE_KEYSTORE:-}${SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD:-}${SIMPLEOFFICE_RELEASE_KEY_ALIAS:-}${SIMPLEOFFICE_RELEASE_KEY_PASSWORD:-}${ANDROID_RELEASE_KEYSTORE_BASE64:-}${ANDROID_RELEASE_KEYSTORE_PASSWORD:-}${ANDROID_RELEASE_KEY_PASSWORD:-}" ]] || exit 64
cd "$checkout"
sources=(
    SimpleOffice4Me-Android-FFmpeg-source.tar
    SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS
    SimpleOffice4Me-Android-Piper-source.tar.gz
    SimpleOffice4Me-Android-Piper-source.json
)
native_sbom=SimpleOffice4Me-Android-native-media.cdx.json
companions=("${sources[@]}" "$native_sbom")
audit_receipt=Android-Python-Audit.json
[[ "$apk" == "$directory/${apk##*/}" ]] || exit 64
verify_asset_set() {
    local phase=$1 item name found
    local expected=("${apk##*/}" "${apk##*/}.sha256")
    case "$phase" in
        initial) ;;
        staged) expected+=("${companions[@]}") ;;
        collector) expected+=("${companions[@]}" "$audit_receipt") ;;
        *) return 1 ;;
    esac
    for name in "${expected[@]}"; do
        if [[ ! -f "$directory/$name" || ! -s "$directory/$name" || -L "$directory/$name" ]]; then
            printf 'Signed Android evidence: missing or invalid required asset: %s\n' "$name" >&2
            return 1
        fi
    done
    shopt -s dotglob nullglob
    for item in "$directory/"*; do
        found=no
        for name in "${expected[@]}"; do
            if [[ "${item##*/}" == "$name" ]]; then found=yes; break; fi
        done
        if [[ "$found" != yes ]]; then
            echo "Signed Android evidence: unexpected asset in exact $phase set." >&2
            return 1
        fi
    done
}
case "$mode" in
    stage) verify_asset_set initial ;;
    verify-staged) verify_asset_set staged ;;
    verify) verify_asset_set collector ;;
esac
original_digest=$(sha256sum -- "$apk")
receipt="$directory/${apk##*/}.sha256"
[[ $(wc -c < "$receipt") -le 512 ]]
receipt_line=$(cat -- "$receipt")
[[ "$receipt_line" == "${original_digest%% *}  ${apk##*/}" ||
   "$receipt_line" == "${original_digest%% *}  artifacts/android/${apk##*/}" ]]
# Native inventory and OCR payload checks apply to both producer and collector.
python -m tools.android_release_media_inventory "$apk" --permissions "$permissions"
python -m tools.check_android_photo_ocr_apk "$apk"
verify_sources() {
    local source_dir=$1
    python -m tools.android_ffmpeg_release_sources verify "$apk" "$source_dir" --trusted-checkout "$checkout"
    python -m tools.android_piper_release_sources verify "$apk" "$source_dir" --trusted-checkout "$checkout" --commit "$GITHUB_SHA"
    for file in "${sources[@]}"; do
        [[ -s "$source_dir/$file" && ! -L "$source_dir/$file" ]]
    done
    [[ "$(sha256sum -- "$apk")" == "$original_digest" ]]
}
if [[ "$mode" == stage ]]; then
    for file in "${companions[@]}"; do
        [[ ! -e "$directory/$file" && ! -L "$directory/$file" ]]
    done
    umask 077
    intermediate=$(mktemp -d "$RUNNER_TEMP/simpleoffice-signed-source.XXXXXXXX")
    trap 'rm -rf -- "$intermediate"' EXIT
    python -m tools.check_android_ffmpeg_apk "$apk"
    python -m tools.check_android_piper_apk "$apk" "${SIMPLEOFFICE_ANDROID_PIPER_STAGE:?}" --release-inventory
    python -m tools.android_ffmpeg_release_sources stage "$apk" "$intermediate" "${SIMPLEOFFICE_ANDROID_FFMPEG_SOURCE:?}"
    cp -- "$SIMPLEOFFICE_ANDROID_PIPER_STAGE/piper-corresponding-source.tar.gz" "$intermediate/${sources[2]}"
    python -m tools.android_piper_release_sources stage "$apk" "$intermediate" --trusted-checkout "$checkout" --commit "$GITHUB_SHA"
    verify_sources "$intermediate"
    python -m tools.android_native_media_sbom stage "$apk" "$intermediate" --trusted-checkout "$checkout" --commit "$GITHUB_SHA"
    for file in "${companions[@]}"; do
        mv -- "$intermediate/$file" "$directory/$file"
    done
fi
# The stage and disposable rehearsal run before the Python audit. Collectors
# require the receipt asset, whose contents are independently checked downstream.
if [[ "$mode" == verify ]]; then verify_asset_set collector; else verify_asset_set staged; fi
verify_sources "$directory"
python -m tools.android_native_media_sbom verify "$apk" "$directory" --trusted-checkout "$checkout" --commit "$GITHUB_SHA"
[[ "$(sha256sum -- "$apk")" == "$original_digest" ]]

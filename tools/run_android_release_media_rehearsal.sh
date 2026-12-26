#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Exercise the exact non-debuggable APK locally in CI. Never upload an APK or a key.
set -euo pipefail

[[ "$#" == 2 && "${GITHUB_ACTIONS:-}" == true && "${GITHUB_EVENT_NAME:-}" == pull_request \
    && -d "${RUNNER_TEMP:-}" && "${SIMPLEOFFICE_ANDROID_ABI:-}" == arm64-v8a \
    && "${SIMPLEOFFICE_ANDROID_DEVICE_SMS:-0}" == 0 ]] || exit 64
[[ -z "${SIMPLEOFFICE_RELEASE_KEYSTORE:-}${SIMPLEOFFICE_RELEASE_KEYSTORE_PASSWORD:-}${SIMPLEOFFICE_RELEASE_KEY_ALIAS:-}${SIMPLEOFFICE_RELEASE_KEY_PASSWORD:-}" ]] || exit 64
root=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
piper_test=$(realpath -- "$1")
ffmpeg_test=$(realpath -- "$2")
[[ -f "$piper_test" && -f "$ffmpeg_test" && "$piper_test" != "$ffmpeg_test" ]]
piper_stage=${SIMPLEOFFICE_ANDROID_PIPER_STAGE:?}
ffmpeg_source="$RUNNER_TEMP/simpleoffice-ffmpeg/source"
test -d "${SIMPLEOFFICE_ANDROID_FFMPEG_JNILIBS:?}"
test -d "${SIMPLEOFFICE_ANDROID_FFMPEG_NOTICE:?}"
umask 077
stage=$(mktemp -d "$RUNNER_TEMP/simpleoffice-media-release.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT

# This task prepares only an ephemeral PR rehearsal, not the public release.
# Build the unsigned-by-us instrumentation input before constructing the key.
gradle_args=(--no-daemon --no-build-cache --no-configuration-cache)
test_output="$root/android/apk/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"
(cd android/apk && gradle "${gradle_args[@]}" -PsimpleofficeAndroidPdfOcrAcceptance=true assembleDebugAndroidTest)
cp -- "$test_output" "$stage/raw-pdf.apk"

sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:?}}
apksigner="$(find "$sdk/build-tools" -type f -name apksigner | sort -V | tail -n 1)"
aapt="$(find "$sdk/build-tools" -type f -name aapt | sort -V | tail -n 1)"
zipalign="$(find "$sdk/build-tools" -type f -name zipalign | sort -V | tail -n 1)"
test -x "$apksigner" && test -x "$aapt" && test -x "$zipalign"
key="$stage/disposable.jks"
alias='media-rehearsal'
export MEDIA_REHEARSAL_PASSWORD
MEDIA_REHEARSAL_PASSWORD=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')
echo "::add-mask::$MEDIA_REHEARSAL_PASSWORD"
keytool -genkeypair -noprompt -storetype JKS -keystore "$key" -alias "$alias" \
    -storepass:env MEDIA_REHEARSAL_PASSWORD -keypass:env MEDIA_REHEARSAL_PASSWORD \
    -keyalg RSA -keysize 2048 -validity 2 -dname 'CN=SimpleOffice4Me ephemeral media rehearsal'
certificate=$(keytool -exportcert -keystore "$key" -alias "$alias" -storepass:env MEDIA_REHEARSAL_PASSWORD | sha256sum)
certificate=${certificate%% *}
(cd android/apk && gradle "${gradle_args[@]}" \
    "-PsimpleofficeReleaseKeystore=$key" "-PsimpleofficeReleaseKeystorePassword=$MEDIA_REHEARSAL_PASSWORD" \
    "-PsimpleofficeReleaseKeyAlias=$alias" "-PsimpleofficeReleaseKeyPassword=$MEDIA_REHEARSAL_PASSWORD" \
    assembleRelease)
apk="$stage/app-release-rehearsal.apk"
cp -- android/apk/app/build/outputs/apk/release/app-release.apk "$apk"
for input in "$piper_test" "$ffmpeg_test" "$stage/raw-pdf.apk"; do
    case "$input" in
      "$piper_test") instrument=piper ;;
      "$ffmpeg_test") instrument=ffmpeg ;;
      *) instrument=pdf ;;
    esac
    # These disposable instrumentation APKs need the same v2 certificate as
    # the app, not SDK-dependent extra schemes or a v4 sidecar.
    "$apksigner" sign --v2-signing-enabled true --v3-signing-enabled false --v4-signing-enabled false \
        --ks "$key" --ks-key-alias "$alias" --ks-pass env:MEDIA_REHEARSAL_PASSWORD \
        --key-pass env:MEDIA_REHEARSAL_PASSWORD --out "$stage/test-$instrument.apk" "$input"
done
rm -- "$key"
unset MEDIA_REHEARSAL_PASSWORD

rehearsal_error() {
    printf 'Android media rehearsal: %s (%s)\n' "$2" "${1##*/}" >&2
    exit 1
}
signer_report_error() {
    # Never echo the raw report, certificate fingerprint or subject DN.
    local verified_schemes
    verified_schemes=$(sed -nE 's/^Verified using (v1|v2|v3|v3\.1|v3\.2|v4) scheme \([^)]*\): true$/\1/p' \
        "$stage/certificate.txt" | paste -sd ',' -)
    printf 'Android media rehearsal signer report: count-fields=%d certificate-fields=%d schemes=%s\n' \
        "${#signer_counts[@]}" "${#digest_lines[@]}" "${verified_schemes:-none}" >&2
    rehearsal_error "$candidate" "$1"
}
for candidate in "$apk" "$stage"/test-*.apk; do
    "$apksigner" verify --verbose --print-certs "$candidate" > "$stage/certificate.txt" ||
        rehearsal_error "$candidate" 'APK signature verification failed'
    mapfile -t signer_counts < <(grep '^Number of signers:' "$stage/certificate.txt")
    mapfile -t digest_lines < <(grep -i ' certificate SHA-256 digest:' "$stage/certificate.txt")
    grep -Fxq 'Verified using v2 scheme (APK Signature Scheme v2): true' "$stage/certificate.txt" ||
        signer_report_error 'APK Signature Scheme v2 did not verify'
    [[ ${#signer_counts[@]} == 1 && "${signer_counts[0]}" == 'Number of signers: 1' ]] ||
        signer_report_error 'expected exactly one APK signer'
    if [[ "$candidate" == "$stage"/test-*.apk ]] &&
        grep -Eq '^Verified using (v3(\.[12])?|v4) scheme \([^)]*\): true$|^Verified for SourceStamp: true$' \
            "$stage/certificate.txt"; then
        signer_report_error 'unexpected additional instrumentation APK signature scheme'
    fi
    # Android Build Tools use either the numbered or scheme-specific label.
    # Do not silently ignore additional certificate fingerprints.
    signer_line='^(Signer #1|V2 Signer:) certificate SHA-256 digest: ([[:xdigit:]]{64})$'
    [[ ${#digest_lines[@]} == 1 && "${digest_lines[0]}" =~ $signer_line ]] ||
        signer_report_error 'expected one recognized APK signer certificate SHA-256'
    signer=${BASH_REMATCH[2]}
    [[ "${signer,,}" == "$certificate" ]] ||
        rehearsal_error "$candidate" 'APK signer certificate does not match the rehearsal key'
done
"$zipalign" -c -P 16 4 "$apk" || rehearsal_error "$apk" '16 KiB package alignment check failed'
"$aapt" dump badging "$apk" > "$stage/badging.txt"
grep -Eq "^package: name='de[.]simpleoffice4me[.]android' " "$stage/badging.txt" ||
    rehearsal_error "$apk" 'unexpected application ID'
if grep -q '^application-debuggable' "$stage/badging.txt"; then
    rehearsal_error "$apk" 'release rehearsal APK must not be debuggable'
fi
"$aapt" dump permissions "$apk" > "$stage/permissions.txt"
python -m tools.android_release_media_inventory "$apk" --permissions "$stage/permissions.txt" > "$stage/native-sha256.txt"
python -m tools.check_android_ffmpeg_apk "$apk"
python -m tools.check_android_photo_ocr_apk "$apk"
python tools/check_android_piper_apk.py "$apk" "$piper_stage" --test-apk "$stage/test-piper.apk"

# Use already verified build-time source evidence. Do not fetch a different tree
# or run a publishing workflow. #1686 independently develops the release receipt.
test -s "$piper_stage/piper-corresponding-source.tar.gz"
for item in ffmpeg-9.1.tar.xz ffmpeg-9.1.tar.xz.asc signer.asc COPYING.LGPLv2.1 LICENSE.md SHA256SUMS \
    build_android_ffmpeg.sh stage_android_ffmpeg_jnilibs.sh; do
    test -s "$ffmpeg_source/$item"
done
(cd "$ffmpeg_source" && sha256sum --strict -c SHA256SUMS)
read -r digest _ < <(sha256sum -- "$apk")
chmod a-w -- "$apk"
printf 'Ephemeral release rehearsal APK SHA-256 before install: %s\n' "$digest"
bash tools/run_android_piper_acceptance.sh "$apk" "$stage/test-piper.apk" "$stage/test-ffmpeg.apk" "$stage/test-pdf.apk"
read -r checked _ < <(sha256sum -- "$apk")
[[ "$checked" == "$digest" ]]

# Exercise the exact pre-audit native evidence contract with this already tested,
# locally signed, non-public PR APK and actual source archives. Never upload
# these private rehearsal files; the outer trap removes the entire directory.
evidence_dir="$stage/release-evidence"
mkdir -- "$evidence_dir"
evidence_apk="$evidence_dir/SimpleOffice4Me-Android-arm64-RELEASE-$(date -u +%Y%m%d)-${GITHUB_RUN_ID:?}.apk"
cp -- "$apk" "$evidence_apk"
cmp --silent "$apk" "$evidence_apk"
printf '%s  %s\n' "$digest" "${evidence_apk##*/}" > "$evidence_apk.sha256"
SIMPLEOFFICE_ANDROID_DEVICE_SMS=0 SIMPLEOFFICE_ANDROID_FFMPEG_SOURCE="$ffmpeg_source" \
    bash tools/android_signed_media_evidence.sh stage "$evidence_apk" "$evidence_dir" "$root" "$stage/permissions.txt"
SIMPLEOFFICE_ANDROID_DEVICE_SMS=0 \
    bash tools/android_signed_media_evidence.sh verify-staged "$evidence_apk" "$evidence_dir" "$root" "$stage/permissions.txt"
cmp --silent "$apk" "$evidence_apk"
[[ "$(sha256sum -- "$apk" | cut -d' ' -f1)" == "$digest" ]]
printf 'Android native-media source and SBOM evidence: verified on disposable APK\n'

printf '%s\n' \
    'Ephemeral ARM64 release-variant media rehearsal, no APK or key uploaded.' \
    "Checkout: $(git rev-parse HEAD)" "APK SHA-256: $digest" "Test signer SHA-256: $certificate" \
    "FFmpeg source SHA-256: $(sha256sum -- "$ffmpeg_source/ffmpeg-9.1.tar.xz" | cut -d' ' -f1)" \
    "Piper source SHA-256: $(sha256sum -- "$piper_stage/piper-corresponding-source.tar.gz" | cut -d' ' -f1)" \
    'OFFLINE: Piper German test fixture, FFmpeg/ffprobe WAV conversion, Tesseract PDF OCR.' \
    'This does not certify public release, photo-import UI, FFplay or physical devices.' \
    | tee -a "${GITHUB_STEP_SUMMARY:?}"
{ printf '\n```text\n'; cat "$stage/native-sha256.txt"; printf '```\n'; } >> "$GITHUB_STEP_SUMMARY"

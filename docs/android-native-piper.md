# Android native Piper draft (issue #1329)

The ordinary APK is unchanged unless a development build explicitly stages
Piper. Native code must be inside the Android package; a desktop Linux binary,
Termux and Android's own system TTS never substitute for this provider.

* Run `bash tools/build_android_piper.sh /tmp/simpleoffice-piper arm64-v8a`
  with Android NDK 30.0.16248370, CMake 3.22.1 and Python 3 installed on Linux.
* Set `SIMPLEOFFICE_ANDROID_PIPER_STAGE=/tmp/simpleoffice-piper` before building
  the existing APK if the verified local development bundle should be included.
  The same source can still build without the variable and will report Piper as
  unavailable. This is not a switch to enable Piper in public builds.
* The dedicated CI job installs a **test-only APK** without INTERNET permission
  on a fresh API 35 emulator supporting ARM64 translation. It runs the same
  loader and renderer, generates two different non-silent PCM WAVs from the
  project’s pinned German voice and checks cancellation. The test APK is not
  the ordinary SimpleOffice APK or a release artifact.
* The Setup page separates bundled engine availability from the German voice.
  The download and selection remain explicit, with no new English download
  allowed in the embedded APK. Android system voice remains separately opted in.
* The FFmpeg and OCR drafts also edit Android runtime/setup surfaces. Keep the
  separate stage/feature checks when rebasing; resolve shared-context conflicts
  without replacing their branches' capability inventory entries.
* The ordinary Android PR job also rebuilds the same app with the native stage
  and installs it on a fresh offline emulator, after the stock artifact has
  already been collected. The CC0 voice fixture resides only in the distinct
  instrumentation APK. The check runs the installed app's verified model
  manager and normal render function under its UID; it does not claim UI
  playback or use or change any signing secrets. If and only if that test
  passes, the workflow uploads the exact tested debug-signed APK with SHA-256,
  attribution and corresponding GPL source. The German model is not bundled.
  The CI APK is not an in-place update for an officially signed app.
* Before opted-in public distribution, review all corresponding-source and
  notice obligations, build/install the ordinary signed APK, verify the
  ordinary setup/Reader/Kids flow and confirm behavior on a physical Android
  ARM64 device. The native provider currently only accepts the already
  verified German Thorsten Scratch voice. English provenance and native
  acceptance remain separate; this draft does not distribute an English voice.

The build pins official Piper v1.8.0 and the eSpeak NG source revision used by
that release. It compiles eSpeak language data from the same source, and uses
only Microsoft ONNX Runtime Android's CPU native object and public headers
from Maven Central. Its independent SHA-256 pin is corroborated by
[memry #4593](https://github.com/memrynote/memry/issues/4593); the build also
requires the official Maven Central publisher checksum. ONNX Java libraries
and telemetry ContentProvider are not packaged, and the native environment
explicitly disables telemetry before opening any voice.

## Kurzfassung

Dieser Entwurf nutzt eingebautes Piper statt Android-Stimme oder Linux-Wheel.
Die normale APK bleibt zunächst unverändert. Der separate CI-Test prüft
deutsche Spracherzeugung ohne Internet mit einer ARM64-Test-APK. Eine regulär
signierte APK und ein echtes Handy sind weitere Abnahmen.

The eSpeak data is a gzip-compressed tar stream stored under the fixed asset
`android-piper/espeak-data-v1.bundle`. The opaque suffix makes packaging retain
that name and the original gzip bytes; acceptance verifies both and does not
fall back to altered or external resources.

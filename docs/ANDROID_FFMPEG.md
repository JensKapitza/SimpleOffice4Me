# Android FFmpeg: native prerequisite (Refs #1329)

The desktop FFmpeg installer is for glibc Linux x86_64; it is not suitable for Android. Do not copy a desktop binary into Android storage or run executables from the writable app home.

The dedicated prerequisite workflow builds FFmpeg and ffprobe from the upstream 9.1 source. It verifies the upstream PGP release signer against the fingerprint listed on the [official download page](https://ffmpeg.org/download.html#releases) before extraction. It uses the same pinned NDK version and API floor as the Android project (NDK 30.0.16248370, API 24), and builds for arm64-v8a and x86_64. This is a fixed local-file/pipe profile. Network protocols, GPL/nonfree configurations, device capture, host autodetection and FFplay are not included. Other decode/encode combinations must be verified before advertising them.

On a **fresh disposable Android 35 x86_64 emulator** the workflow checks a synthetic MPEG-4 MP4 using FFmpeg and ffprobe; it seeks and decodes a PNG frame, verifies exact dimensions, and generates/probes a local PCM WAV. The ARM64 build checks ELF architecture and Android dynamic interpreter; this is not physical-device acceptance. The staging step produces `libffmpeg_tool.so`, `libffprobe_tool.so`, and six private `libsoffmpeg_*.so` dynamic libraries with matching SONAME/NEEDED entries, an origin-local RUNPATH, and verified 16 KiB ELF load alignment. The emulator test runs these staged names without setting `LD_LIBRARY_PATH`. No binaries are published by this workflow.

The prerequisite workflow alone does not make FFmpeg available in an APK. Android 10+ prevents execution from the app's writable home. A successful x86_64 emulator tool smoke is not proof of ARM64 APK startup, permissions, video playback, or a full supported codec list.

## APK integration

The ordinary CI build stages the exact verified Android files with
`SIMPLEOFFICE_ANDROID_FFMPEG_JNILIBS` and passes the accompanying license/digest
assets through `SIMPLEOFFICE_ANDROID_FFMPEG_NOTICE`. It checks the staged bytes
against both generated APKs and rejects any non-AArch64 or 32-bit ELF stored under `lib/arm64-v8a/`, even if it matches the staged file. The ARM64 build uses `--target-os=android --arch=aarch64` with NDK `aarch64-linux-android24-clang`, and the Android app CI selects `arm64-v8a`. The x86_64 prerequisite does not supply files to the ARM64 APK. The ordinary CI build also includes the matching source archive, signatures
and build recipes in the installable APK artifact. An offline test calls the
tools as the installed APK UID. Without these files, the Android runtime reports
the engines as absent and never falls back to a desktop binary or a writable
app-data executable. FFplay is not included; Android supplies media playback.

This does not turn on the toolchain for the separately signed public-release
workflow. Before public distribution, review the complete LGPL notice, matching
source availability and distribution terms; finish validated signed-APK
packaging and a real playback/processing test. See the upstream
[FFmpeg distribution checklist](https://ffmpeg.org/legal.html#License-Compliance-Checklist).

This local-file profile supports thumbnail/probe and the tested PCM conversion.
It does not provide libx264 or desktop RTP capture. Do not equate an available APK
FFmpeg with any desktop codec; H.264 export remains available on configured desktop hosts.

## Runner package provisioning

The ordinary APK and standalone FFmpeg workflows install `patchelf` on their
Ubuntu 24.04 amd64 runners using an isolated APT source list, metadata and archive
directories. Both refresh and installation use the same official Noble
release, updates and security sources, signed by the runner's Ubuntu archive
keyring. An unrelated runner repository cannot block this step, and a failure
from the scoped sources still aborts it. Global sources, keyrings and cached
lists are untouched. This does not change FFmpeg source verification, target
ABI, staged binaries or the public signing workflow.

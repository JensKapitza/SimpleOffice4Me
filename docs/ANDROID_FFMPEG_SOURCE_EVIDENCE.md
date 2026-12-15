# Android FFmpeg: Bind corresponding source to the tested APK

This tool prepares distribution evidence; it does not sign, publish, extract an upstream archive, install an APK, or approve a release.

1. Reuse the pinned build in `tools/build_android_ffmpeg.sh`. Keep its upstream signature check and its exact staged native ABI and payload verification in `tools/check_android_ffmpeg_apk.py`.
2. Produce the final APK. Run the existing certificate, app identity and ABI checks first. From the same trusted build job, use `python -m tools.android_ffmpeg_release_sources stage <apk> <output-directory> <staged-ffmpeg-source-directory>`. The output is a fixed source archive and SHA-256 receipt, tied to the exact APK file.
3. At the trusted artifact collection step use `python -m tools.android_ffmpeg_release_sources verify <same-apk> <output-directory>`. Reject missing or mismatched files. The verifier independently checks the exact set of regular archive members, their upstream source digest and notices against the APK’s embedded record, without extracting anything to disk. Publish only after all usual release checks and matching native dependency inventory/notice evidence are complete. This receipt is not a replacement for the APK signature, upstream signature, license information, SPDX declarations, an SBOM, or an Android-device acceptance test.

No release workflow has been wired to this helper yet. No published or debug APK was altered. Local test: `python -m unittest -v tests.test_android_ffmpeg_release_sources` using synthetic source inputs and an APK-shaped ZIP fixture.

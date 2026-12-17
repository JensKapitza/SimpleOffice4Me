# Android preview release metadata

The project preview attaches `Android-Preview.json` only with the regular signed ARM64 package. The existing APK verifier checks the approved update certificate, package identity, APK checksum and excluded SMS permissions before emitting the metadata. The preview collector checks that the uploaded copy matches the descriptor, and the publish job checks the staged bundle and asset list before promoting the prerelease.

The version 1 descriptor gives the numeric manifest `version_code`, Android `app_id` and `abi`, exact APK `asset` and `sha256`, full `commit`, corresponding `tag` and explicit `channel: preview`. No URL, secret or private data is written. A draft or prepared workflow artifact is not a public update; future clients must consult only an actual public GitHub prerelease in the expected repository. A stable-only client must not offer a preview. The descriptor does not install an APK and does not replace Android's own signature and update checks.

The verifier now rechecks the signed artifact digest after the SDK checks and reuses the already validated manifest output for version metadata. A changed artifact fails verification; preview metadata must still match that original digest. The collector's existing checksum of the copied APK remains necessary. The staging directory must remain trusted; these checks do not isolate it from a concurrent writer able to replace and restore files between checks.

The currently installed Android launcher is not changed here. A later client change can replace the source-code version scrape with this release evidence. Old releases are unchanged and do not have this asset.

Local tests: `python -m unittest -v tests.test_project_preview_release tests.test_verify_project_release_apk`. These include mutation and inconsistent manifest-output regression cases, use synthetic data and do not sign or publish an APK.

The common release verifier checks the actual `aapt dump badging` native-code declaration in all modes (including the stable archive and version-code-only mode). Missing, mixed, duplicate or wrong ABI declarations fail closed; an ARM64 filename alone is not evidence of the architecture.

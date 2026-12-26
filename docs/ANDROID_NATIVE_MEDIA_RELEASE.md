# Android native media release evidence

The ordinary signed ARM64 release, not the optional SMS-import APK, includes
the native media payload only after the prepared release sources and APK
inventory have passed checks. The production Android update certificate check
remains independent. No test voice is distributed.

## Evidence accompanying the APK

- The versioned APK and its SHA-256 sidecar.
- FFmpeg corresponding source archive and checksum receipt.
- Piper/eSpeak corresponding source archive and receipt.
- `SimpleOffice4Me-Android-native-media.cdx.json`: CycloneDX 1.6 inventory of
  the native media subset, tied to the exact APK SHA-256 and source revision.
  It includes FFmpeg, Tesseract, Leptonica, cpu_features, Piper, eSpeak NG,
  ONNX Runtime and tessdata_fast build pins; actual packaged library/model,
  pronunciation-data and notice hashes. The ONNX AAR pin is separate from the
  actual APK library digest. The source companion hashes are independently
  bound. Source/recipe pins are not binary version detection.
- The native media SBOM marks its composition **incomplete**: it is not the
  global inventory of the APK. Existing Python, Gradle and other inventories
  are not replaced. A valid SBOM is not proof of vulnerability-free code,
  licensing compliance or device runtime success.

## Data flow (design sketch, not a screenshot or device test)

```text
Trusted commit + pinned native inputs
  -> build ARM64, no test voice
  -> sign with ordinary update key, remove key material
  -> verify certificate + APK + source bundles
  -> build native-media SBOM of the exact signed bytes
  -> collector verifies APK, sources and deterministically regenerates SBOM
  -> validate CycloneDX schema, check exact copied bytes
  -> normal draft/prerelease or explicitly triggered stable path
```

The existing normal signing and publication gates still apply. The PR-only non-debuggable emulator rehearsal also runs the exact media
evidence producer and collector on a private copy of the tested APK and real
build-time source archives. It verifies the copy and original byte identity,
then removes the staging directory without uploading the APK or key.
This remains separate from production signing, and
physical device acceptance remains separate again. On a missing or altered
source receipt, unexpected payload, inventory mismatch or schema failure, the
release collection fails. There is no fallback to an incomplete media package.

## Historical source archive verification (2026-12-25)

The Piper archive validator's content-checking portion was executed against
GitHub Actions artifact 17727038774 from run 51472285359, a **debug** APK and its
corresponding-source archive from checkout
`4284ba635fb67f50adf3cf47a2da80d903717236`. The artifact ZIP and both inner
files matched their recorded SHA-256 values. The actual source digest
`e50af2c26a3dfcf9961c7f91f09565e83414ba28829c771be2dd06b52417e6cc`
also matches the source archive reported by the merged #1700 rehearsal.
The bounded archive stream, five exact build recipes, five actual APK notice
hashes, upstream license copies and required source members passed. All five
recipe files also matched #1709's current checkout byte-for-byte. This checks
real archive structure and source/notice relationships, **not** the production
APK identity or signer, complete licensing compliance, or the final signed
receipt path; those remain the scope of the new PR rehearsal and release gates.

The two staged Piper ELF libraries retain their exact bytes through Gradle
packaging, just like the staged FFmpeg executables. The scoped
`keepDebugSymbols` setting prevents a second strip of only these two files; it
does not enable a debuggable APK or relax the release payload comparison.
The emulator rehearsal must pass the production evidence gate after all
three offline media checks.

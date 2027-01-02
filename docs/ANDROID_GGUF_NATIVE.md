# Native Android GGUF: initial import boundary (#1912)

**Status:** header preflight and a draft native Android storage UI; no inference library or model in the
ordinary APK yet. No provider or background task is activated. The isolated fixture inference is not
proof of normal APK inference. An accepted file header must never be shown as an installed/loaded working model.

## Proposed immutable engine input

The first evaluation pin is llama.cpp nightly tag `b13726`, commit
`5ddea817bd72a4963cc769c8c81ca11a7e0a6b40`. It is a pre-release, not a stability
or security certification. The upstream release enumerates Android ARM64 CPU:
[release](https://github.com/ggml-org/llama.cpp/releases/tag/b13726).
[Exact Android guide](https://github.com/ggml-org/llama.cpp/blob/5ddea817bd72a4963cc769c8c81ca11a7e0a6b40/docs/android.md),
[JNI reference tree](https://github.com/ggml-org/llama.cpp/tree/5ddea817bd72a4963cc769c8c81ca11a7e0a6b40/examples/llama.android)
and [MIT license](https://github.com/ggml-org/llama.cpp/blob/5ddea817bd72a4963cc769c8c81ca11a7e0a6b40/LICENSE)
are references, not vendored source. GitHub blobs verified at that commit:
LICENSE `e7dca554bcb802f98408383a864404e3aa4eacca`, Android guide
`b36f05e65a93f9b65aad700de2ca635f40726324`, llama.h
`ad6da2f125f5ee7b9005802d59c9a1c98804b53f` and gguf.h
`7423d3fcce66e066d52c949ae90493572d72bd99`.
Do not select HEAD at build time or use unreviewed binaries. This pin must be
security/compatibility-reviewed before the engine goes into the normal APK.

## Build and acceptance boundary (not wired)

1. Stage the reviewed upstream tree in an isolated CI build input, verify full
   commit (and source archive SHA if using an archive); reject unexpected
   submodules/dependencies. Build separate NDK CMake project following the existing
   Piper pattern, Android `arm64-v8a`, app's actual minSdk, portable CPU baseline
   and runtime feature selection. Disable native host tuning, OpenMP, GPU/remote
   backends, HTTP/server/CLI in the shipping library; resolve exact pin's CMake
   options from source and fail on unexpected outputs. 16-KiB ELF page alignment
   and actual Android-native ABI inspection, no Linux-host ELF in the APK. No
   implicit build-time fetch in normal APK until this isolated stage is verified;
   no runtime pip, Termux, HTTP server or cloud fallback.
2. Keep the existing Piper/OCR/FFmpeg libraries intact. The new isolated app-owned
   inference service uses a bounded IPC contract: explicit owned model reference,
   open verified app-private file, load/unload, one request, bounded UTF-8 prompt,
   context/token/thread/RAM admission, cancel/deadline and neutral failure. Never
   pass browser paths or user URIs to JNI, never trust filename or GGUF metadata
   as authority. No provider tools, attachments or network. Native service failure
   must not end the document process.
3. Record exact source pin, all linked third-party source/licences and build
   toolchain, inputs/output SHA, Android ABI and native SBOM/receipt in existing
   `tools/android_native_media_sbom.py` / APK verification family when actual
   linked library exists. MIT upstream attribution travels with distributed
   library/source; separately review all linked transitive licenses. Do not list
   unbuilt libraries as packaged, and no APK/signature change in this preflight.
4. For a genuine test inference, upstream uses the 260K test architecture and
   the C++ converter in
   [its CPU workflow at the pin](https://github.com/ggml-org/llama.cpp/blob/5ddea817bd72a4963cc769c8c81ca11a7e0a6b40/.github/workflows/build-cpu.yml).
   Original author [karpathy/tinyllamas stories260K](https://huggingface.co/karpathy/tinyllamas/tree/main/stories260K)
   lists MIT model license and a dedicated tiny test model. The convenient
   already-converted ggml-org-dev/test-model-stories260K model card is absent;
   do not assume that copy's distribution rights. Before using the original
   model/tokenizer fixture, independently verify exact full model revision and
   per-file SHA256, license and conversion provenance. Obtain in an isolated
   authorized fixture stage, convert with pinned host converter
   `llama-convert-llama2c-to-ggml --copy-vocab-from-model tok512.bin --llama2c-model stories260K.bin --llama2c-output-model fixture.gguf`.
   Confirm GGUF hash and host deterministic greedy token output with fixed
   seed/context, then run same GGUF through actual ARM64 JNI on disposable
   emulator, offline (network isolation independent from loopback); assert actual
   generated token IDs/detokenized response, load/cancel/unload, invalid header,
   unsupported architecture, truncated tensors and insufficient resource
   admission. Test-only fixture, not user-facing model or bundled default.
   No fixture bytes or model download are included here; no inference shown.

## The code in this stage

`gguf_preflight.hpp` checks only a fixed 24-byte little-endian v3 header and
explicit caller-provided limits (declared source size, copy storage reserve, model
size, tensor/metadata count caps). Count plausibility uses overflow-safe lower
bounds. It does not allocate from header values or access disk/network. Unknown
source length is not accepted; SAF can first produce a bounded private staged
copy with independently counted bytes if the provider cannot disclose size.
Files that pass still need bounded streaming/hash/atomic store and pinned-engine
validation, and loading requires separate RAM admission including tensors, KV
cache/context and working memory. Disk space does not imply RAM fit.

`AndroidGgufModelStore` now provides the first Android-side bounded staging
primitive for a file already selected by the user. It streams into the app's
private model directory, enforces both the configured file limit and a storage
reserve, checks the fixed GGUF header lower bound, computes SHA-256 while
copying, syncs before publication, and names the final file by content hash.
Repeated imports verify the existing file before reusing it; cancellation,
invalid headers and size/storage failures remove the temporary copy. This
primitive does not own SAF picker/grant handling; the dedicated native screen
described below uses it. No native loader or agent provider is connected. A header candidate is still
not a validated model or evidence that inference will succeed.
A zero-progress read fails instead of spinning. Cancellation is checked again
inside the publication lock and after duplicate verification; an existing file
must resolve to the exact content-addressed path, not a same-directory symlink.
The importer owns and closes its selected input stream even when storage or directory
validation fails. It rejects impossible fixed headers as soon as the first 24 bytes
are available, before reading or writing further chunks; the final actual-size
check remains mandatory. A source close failure prevents publication.
These are host-tested staging invariants, not a native Android inference proof.

Compile the native contract checks on a trusted host compiler, without fetching
any dependency:

```sh
c++ -std=c++17 -Wall -Wextra -Wpedantic -Werror -fsyntax-only \
  android/apk/app/src/main/cpp/gguf/gguf_preflight_acceptance.cpp
```

The unchanged C++17 acceptance binary was compiled and executed on a Linux
x86-64 host with GCC 14.2.0 (17 compile-time assertions). Its `main` returns
zero; that alone does not demonstrate runtime branches. The separate host-only
runner also compiles and executes the synthetic-input harness:

```sh
python -B tools/gguf_preflight_host_acceptance.py
```

Observed: 20 runtime status cases plus three malformed harness inputs and the
static acceptance all passed. In particular a 61-byte synthetic lower-bound
header may reach `header_candidate`; this is deliberately **not** a valid model.
No APK CMake target has been changed. No NDK binary, inference, real model load
or instrumentation exercised.

### Concrete next isolated inference gate (not executed)

The original author repository's MIT-marked fixture is now pinned to the full
revision `0bd21da7698eaf29a0d7de3992de8a46ef624add` (tokenizer format change):

| file (under `stories260K/`) | published SHA-256 |
| --- | --- |
| `stories260K.bin` | `b0a507e7ad0f626624f17112325e66691f9076d622e1d3274d103d00299f2696` |
| `tok512.bin` | `037cb335abb25d1fa9e8ecae30ed2a3a8ace9302862ebcdc05d51a6bbb10c312` |

Author's [revision](https://huggingface.co/karpathy/tinyllamas/commit/0bd21da7698eaf29a0d7de3992de8a46ef624add),
[model file hash](https://huggingface.co/karpathy/tinyllamas/blob/main/stories260K/stories260K.bin),
[tokenizer file hash](https://huggingface.co/karpathy/tinyllamas/blob/main/stories260K/tok512.bin),
and pinned upstream [conversion workflow](https://github.com/ggml-org/llama.cpp/blob/5ddea817bd72a4963cc769c8c81ca11a7e0a6b40/.github/workflows/build-cpu.yml).
These are published metadata, not locally verified file bytes. A bounded HTTPS
attempt at the exact revision timed out before verifying any fixture. The
current host has GCC/make but no CMake/Ninja, Android SDK/NDK or adb; do not
substitute unverified binaries or claim an inference run. Keep fixture use
limited to the test; no redistribution without reviewing its exact license.

On an isolated CI host, stage a reviewed source checkout at the exact commit
above and verify its tree, then fetch only those two files (the model is about
1.06 MB, tokenizer 6.23 kB; 1.2 MB per-file maximum). Verify the published
SHA-256 before the converter reads them, then disconnect external networking
for the actual build/inference acceptance (e.g. isolated disposable container
with no network, after source/tools/fixture staging; no host route changes).
Use a known CMake installation (the exact upstream CMake files declare
3.14...3.28), C++ compiler, and source review. No automatic dependency fetch.
Example proposed host configuration, from the pinned source checkout:

```sh
set -eu
test "$(git rev-parse HEAD)" = 5ddea817bd72a4963cc769c8c81ca11a7e0a6b40
test -f stories260K.bin && test -f tok512.bin
printf '%s\n' \
  'b0a507e7ad0f626624f17112325e66691f9076d622e1d3274d103d00299f2696  stories260K.bin' \
  '037cb335abb25d1fa9e8ecae30ed2a3a8ace9302862ebcdc05d51a6bbb10c312  tok512.bin' | sha256sum -c -
cmake -S . -B host -DCMAKE_BUILD_TYPE=Release -DFETCHCONTENT_FULLY_DISCONNECTED=ON \
  -DLLAMA_BUILD_COMMON=ON -DLLAMA_BUILD_EXAMPLES=ON \
  -DLLAMA_BUILD_TOOLS=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_APP=OFF \
  -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_CONNECT=OFF \
  -DLLAMA_OPENSSL=OFF -DLLAMA_LLGUIDANCE=OFF -DGGML_NATIVE=OFF \
  -DGGML_OPENMP=OFF -DGGML_OPENMP_FETCH=OFF -DGGML_RPC=OFF \
  -DGGML_CPU=ON -DGGML_BLAS=OFF -DGGML_METAL=OFF -DGGML_CUDA=OFF \
  -DGGML_VULKAN=OFF -DGGML_SYCL=OFF -DGGML_WEBGPU=OFF \
  -DGGML_BACKEND_DL=OFF -DBUILD_SHARED_LIBS=OFF
cmake --build host --parallel 2 --target llama-convert-llama2c-to-ggml llama-simple
host/bin/llama-convert-llama2c-to-ggml --copy-vocab-from-model tok512.bin \
  --llama2c-model stories260K.bin --llama2c-output-model fixture.gguf
sha256sum fixture.gguf > fixture.gguf.sha256
sha256sum -c fixture.gguf.sha256
host/bin/llama-simple -m fixture.gguf -n 8 -ngl 0 'One day'
```

The exact pinned `examples/simple/simple.cpp` (`ebb1969fb5d5c53679087154c0d2dfae234865c9`)
uses a greedy sampler, positional prompt and `-n`/`-ngl`; it is not the
completion tool's `-p`/`-c` syntax. Confirm actual token creation, not merely
process exit or echoed prompt. A fixed tiny acceptance wrapper linked to the
same llama library should record the generated token IDs, finite logits,
actual detokenization and decode return status, and compare the host and
ARM64 sequence for the same verified GGUF and fixed parameters. If output
differs due to architecture arithmetic, investigate before accepting; do not
invent expected tokens. Negative cases include truncation, invalid metadata,
unsupported architecture, resource admission and cancellation.

For Android only, use the project's actual pinned SDK CMake `3.22.1`, NDK
`30.0.16248370` and Ninja in a disposable runner. The upstream Android guide
uses `android-28`; SimpleOffice has `minSdk 24`, while Piper's isolated test
currently uses API 26. The first inference test should target **API 28+**
ARM64 without changing the existing app minSdk or media build. Verify the
exact toolchain configuration first. Proposed test-only NDK build uses the
same CPU/no-network flags plus:

```sh
test "$(git rev-parse HEAD)" = 5ddea817bd72a4963cc769c8c81ca11a7e0a6b40
test -s fixture.gguf && test -s fixture.gguf.sha256
sha256sum -c fixture.gguf.sha256
cmake -S . -B android-test -G Ninja -DFETCHCONTENT_FULLY_DISCONNECTED=ON \
  -DCMAKE_TOOLCHAIN_FILE="$ANDROID_NDK/build/cmake/android.toolchain.cmake" \
  -DANDROID_ABI=arm64-v8a -DANDROID_PLATFORM=android-28 \
  -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DGGML_OPENMP=OFF \
  -DGGML_RPC=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_CONNECT=OFF \
  -DGGML_CPU=ON -DGGML_BLAS=OFF -DGGML_BACKEND_DL=OFF \
  -DGGML_CUDA=OFF -DGGML_METAL=OFF -DGGML_VULKAN=OFF \
  -DGGML_SYCL=OFF -DGGML_WEBGPU=OFF -DGGML_OPENMP_FETCH=OFF \
  -DLLAMA_BUILD_COMMON=ON -DLLAMA_BUILD_EXAMPLES=ON \
  -DLLAMA_BUILD_TOOLS=OFF -DLLAMA_BUILD_TESTS=OFF \
  -DLLAMA_BUILD_APP=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF \
  -DLLAMA_LLGUIDANCE=OFF -DBUILD_SHARED_LIBS=OFF
cmake --build android-test --parallel 2 --target llama-simple
```

For shipping, omit the examples/common/CLI entirely and link the separately
reviewed private JNI service against the same CPU library. Verify ARM64 ELF,
all linked libraries, 16 KiB page alignment and native-media SBOM receipts
before APK wiring. Use a disposable ARM64 emulator at API 28+ with isolated
network for the same fixture and actual greedy token/decode proof, then the
real app-owned private JNI service with cancellation/unload and process
isolation. No real device, no provider account, no change to Piper/FFmpeg and
no signing/release until those independent gates succeed.

![Sketch: local model setup and separate engine/inference readiness](screenshots/android-gguf-local-setup-sketch.svg)

### Dedicated hosted acceptance candidate (not executed locally)

`.github/workflows/android-gguf-acceptance.yml` is a separate manual/path-triggered
acceptance workflow, not the normal APK workflow. The x86-64 Ubuntu runner
uses the same pinned checkout, Java and Gradle actions and SDK package versions
as the existing Piper test. The exact upstream commit and tiny fixture inputs
are checked before the offline build. A single native test implementation is
compiled into a host executable and a true ARM64 NDK shared ELF, using the
pinned llama.cpp API. It runs a fixed prompt, one CPU thread, bounded context,
greedy decoded token IDs and detokenized bytes (hex), without echoing the prompt.
The host and Android results must match exactly; no expected output is guessed.
The Android JNI library is packaged solely in `tests/android-gguf-smoke`, a
debug fixture APK with no Internet permission and minSdk 28 (not the product's
minSdk). The runner verifies the same fixture and ELF SHA in the APK, actual
ARM64 ELF architecture/16 KiB alignment, exact APK hash before and after the
run, API 35 x86-64 disposable emulator with ARM64 native bridge advertised,
64-bit process, offline controls, current fixture SHA, generated tokens and
one successful raw instrumentation code. Only metadata/token receipts and the
upstream MIT license text are uploaded; no model, APK or production artifact.

This path deliberately reuses the established Piper native-bridge test model.
The [GitHub ARM runner image](https://github.com/actions/runner-images/blob/main/images/ubuntu/Ubuntu2404-Arm64-Readme.md)
does not enumerate an installed Android SDK and [ARM KVM tracking](https://github.com/actions/runner-images/issues/14062)
reports no nested ARM64 KVM. Therefore no claim of a true ARM64 Android guest or
physical hardware is made. If source/fixture/toolchain/bridge/AVD/inference
fails, the new workflow fails; there is no mock or x86 JNI fallback. The
actual hosted run, native compilation, inference and Android execution remain
unverified locally. Shipping model import, engine lifecycle/cancellation,
resource admission, signed APK and physical ARM64 checks remain separate.

The caller's available-space snapshot remains a hard copy budget. The store also checks actual usable filesystem space before staging and before each write; same-process check/write operations are serialized. Falling below the reserve rejects the import and removes its partial file without modifying other models. This is best-effort admission, not an OS reservation against external writers, allocation rounding or filesystem failures.

The private store can reopen a staged model by its lowercase SHA-256 identity, not an arbitrary path. It rejects aliases, incorrect headers, size changes, oversized files and mismatched hashes, checks cancellation between reads, and returns the same read-only descriptor rewound to zero. A future native consumer must use that descriptor rather than reopening the name, and published files must remain immutable within the app-owned directory. Duplicate imports use this same verification and can cancel the re-read without touching the existing file. This is not a native loader, permission grant, or proof of engine compatibility; it cannot protect against code with the same app UID modifying an opened file in place.

### Private staged-model inventory

`AndroidGgufModelInventory.listStored` rediscovers hash-named regular files in the dedicated app-private directory after restart, ordered by claimed identity. It exposes only that identity and the observed byte length, not paths, original names, model architecture, verified hashes or runtime readiness. Partial imports, unrelated names, symbolic links and files outside the caller's size bounds are excluded without deletion. Missing storage is empty; invalid roots and more than 4096 directory entries fail explicitly instead of returning a misleading partial inventory. The Java File listing materializes names before checking this limit; this is not a bound on enumeration memory for an attacker controlling the private directory. No model content is read by this listing; use openVerified on actual selection and separately check engine compatibility. The inventory is displayed by the native model manager; it is not an inference provider.


## Device model manager: explicit local import (draft)

From the Android embedded backend's local extras component manager, an administrator's
page exposes a native-only button. The existing page-bound bridge nonce and live
local URL/foreground checks guard opening the non-exported Activity. No path,
URI, file bytes, model list or model identifier crosses the JavaScript bridge.
The native Activity requests one readable document through Android SAF, with
`EXTRA_LOCAL_ONLY` (a provider hint, not a guarantee of provider behavior), no
persistent grant and no automatic download. A second native confirmation shows
the selected byte count and asks the user to confirm their model-use rights.
The app does not verify model licensing or distribute any model.

The storage library is device-wide app-private and excluded from Android backup
(`getNoBackupFilesDir()/gguf-models`), not a per-agent or server model store.
The first screen accepts a known-size selection only, at most 8 GiB, with
256 MiB free-storage reserve. These are conservative import limits, not model
RAM admission or an OS-level reservation. The actual copy must match the
provider-declared size exactly; a shortened or growing stream is rejected before
publication. The original source is read-only. Work is off the UI thread;
cancellation is cooperative and the SAF cancellation signal is sent on leaving
the screen. A provider blocked inside a read may not return immediately; no
persistent background service or exact cancellation deadline is promised.
A successfully published model remains stored on cancellation after publication.
Tap a stored row to review its claimed identity and observed size, then explicitly
confirm removal of that device-wide private copy. The original SAF document,
other models and partial imports are untouched. The removal rechecks the exact
canonical private path and the displayed size and serializes with publication in
this process. A changed or missing file is rejected and the list is refreshed.
Cancellation before deletion preserves the copy; a completed deletion is not
reversible (the original may be imported again). Same-UID concurrent in-place
replacement is outside this private immutable-file boundary. This does not
introduce any loading or inference action.
Existing candidates, observed size, available disk/RAM and hash identity are
shown without claiming quantization, engine support or load/inference readiness.
The screen does not grant model access to agents, make network requests, or
load/unload any model. Future native loading still needs openVerified, actual
engine compatibility, memory admission and normal APK offline acceptance.

Local verification in this change: real Linux JDK 21 host checks for the exact
length and admission policy; repository JUnit cases exercise the storage
boundary and preserve an existing model on changed input. Android SAF/UI, Gradle,
the actual APK and native inference are not locally verified.

### Recovery after interrupted import

Opening or refreshing the native model manager removes abandoned, unpublished
`import-*.part` copies only when their names match the store's reserved numeric
or UUID format and they are regular canonical files in the private directory.
Creation, registration, recovery and release are serialized in the app process;
active imports, published models, aliases and unrelated files remain untouched.
Recovery stops on cancellation and reports enumeration or deletion failure via
the existing inventory error state. This is not a cross-process locking protocol:
all current store writers and recovery run in the default Android app process.
A future inference process must not write or recover these partial files.
No model validation or inference is implied by recovery.

Before creating the private model directory, staging rejects noncanonical paths,
including an aliased parent. A competing first import may create that directory
between the existence check and mkdirs; staging rechecks that it is the expected
canonical directory rather than failing merely because mkdirs returned false.
A real creation failure still closes the input without publishing anything.
This does not defend against arbitrary concurrent same-UID path replacement.

Cancellation is rechecked immediately after each provider read and inside the
serialized storage-write section. A returned chunk after cancellation is not
validated or written; an existing model remains intact. Blocking provider
reads or filesystem operations are still cooperative, not deadline-bound.

### Explicit stored-file integrity check

Tap a stored model row and choose Verify file (Datei prüfen) to re-read the
selected private copy without modifying it. The check compares the actual size
with the displayed inventory snapshot, validates the fixed header and recomputes
SHA-256 against the content identity using the existing verified-open path.
It runs off the UI thread, shares the publication/removal lock and is cancellable
between reads. The result names the checked identity; no persistent readiness
flag, automatic repair, deletion, model loading or inference is implied.

When returning to the native manager while a canceled worker operation is still
finishing, an inventory refresh remains pending until the visible screen is idle.
An import/removal completion that already starts a refresh consumes that request;
no extra refresh is queued while the picker or confirmation dialog is open.
This prevents a stale model list or resource display after a rapid background/resume.
The worker and storage boundaries are unchanged.

### Descriptor-based native acceptance

The test-only host and ARM64 JNI inference now use the pinned engine's
`llama_model_load_from_file_ptr` API instead of reopening the selected filename.
The reusable native adapter duplicates an exclusively borrowed read-only
descriptor with close-on-exec, requires a regular file, exact positive bounded
size and offset zero, and owns only its duplicate. The caller retains its
descriptor; its shared offset is consumed, so it must not be used concurrently.
The pinned upstream FILE-pointer loader does not own the stream. The smoke keeps
the stream alive until after model and backend teardown and disables mmap for
this tiny fixture; mmap behavior is not covered.

The Android fixture still verifies its SHA-256 before opening its private copy,
then tests rejection of invalid descriptor and wrong size before actual inference.
A Linux host regression exercises writable/invalid/pipe descriptors, size and
offset mismatches, truncation, pathname replacement (original open inode wins),
close-on-exec and caller descriptor ownership. This adapter does not validate
the GGUF contents, protect against same-UID in-place writes, enforce a RAM
budget or integrate the normal APK. Future production use must pass the
verified immutable model descriptor, not reopen its path or accept arbitrary
descriptors across an untrusted interface.

The previous dedicated hosted fixture run 52851207379 completed all steps
successfully (actual host and translated ARM64 offline inference). The new
descriptor-based native end-to-end CI must run again; the local C++17
descriptor regression passed, not the new engine/NDK build.

### Readback before first publication

A newly staged private copy is read back after sync and source close, before
atomic publication. The existing bounded header and SHA-256 verifier checks
its exact size and content identity. A mismatch or cancellation discards only
the partial file. Duplicate imports still verify the existing published copy.
This adds a full sequential read for a new model, with the same bounded buffer
and cooperative cancellation. It is not a physical-media durability guarantee,
protection against arbitrary same-UID modification, or engine validation.

### Cooperative native inference stop

A per-request atomic stop flag and monotonic deadline are connected to the pinned
engine's model-load progress and CPU-decode abort callbacks in the isolated
fixture. The fixture cancels on an actual load callback, requires rejection,
rewinds the same borrowed stream, then loads successfully. It also cancels a real
CPU decode, requires the documented abort code 2, destroys the affected context,
and runs normal token generation with a fresh context. The normal fixture has a
five-minute cooperative deadline, checks stop state before/after decode and
rejects output after a stop. The host-only C++ regression covers explicit
cross-thread stop, expired deadline, missing callback state and request isolation.
No hard timeout, RAM guarantee, normal APK service or user-facing cancel action
is provided yet; a blocked parser/allocation can still require process isolation.
The host helper passed locally; full pinned-engine and ARM64 tests require hosted CI.

### Native fixture RAM admission

Before opening the descriptor or initializing the engine, the isolated native
fixture requires room for the declared model bytes, a fixed 128 MiB working
allowance and at least 256 MiB protected RAM. Android supplies the current
ActivityManager available-memory snapshot and the larger of its low-memory
threshold and the protected reserve; an unavailable/low-memory snapshot fails
closed. The host supplies a synthetic 512 MiB test budget. The subtraction-only
policy rejects insufficient budgets without unsigned overflow. The Android
acceptance also requires a valid descriptor with an insufficient/negative RAM
budget to fail before the normal inference on the same descriptor.

This is a coarse admission gate for a fixed tiny fixture, not a measured
peak-RAM limit, an allocation reservation or a universal GGUF estimate. The
ordinary APK still needs architecture-aware tensor/KV/workspace estimates,
process isolation and controlled lifecycle before accepting arbitrary models.
The 12 host boundary assertions passed; the new engine/Android acceptance is
pending hosted CI.

### No-replace publication of verified private copies

A first import now creates its hash-named final directory entry through
Android's `Os.link` (API 21, below the app's minSdk 24) only after the staged
copy is closed, synchronized and verified. Existing entries, including
dangling symbolic links or a competing entry arriving after the duplicate
check, cannot be overwritten. There is no fallback to an overwriting rename.
An unsupported filesystem or link failure rejects publication and cleans up
the temporary copy. An existing regular verified duplicate still follows the
previous read-only duplicate path.

The temporary name is always removed after the attempt; if the process dies
between linking and cleanup, recovery removes only the abandoned temporary
name, leaving the published bytes under their hash name. A cleanup error is
reported, not silently swallowed; a completed link may already exist and a
later retry will verify it as a duplicate. This is a private same-filesystem
operation, not a general defense against arbitrary same-UID modification or
a power-loss durability guarantee. Local JDK filesystem harness: 3/4 old
(the dangling alias was overwritten), 6/6 new, including competing entry,
link failure, duplicate and abandoned linked-name recovery. The Android
`Os.link` runtime and ordinary APK build require separate hosted verification.

### Native descriptor header recheck

The isolated engine entry point rechecks the exact borrowed regular descriptor
before backend initialization, using the existing bounded GGUF v3 header policy
and the same one-million entry ceilings as Java import. It uses positional reads
of only the fixed 24 bytes so the shared file offset stays zero for llama.cpp.
Wrong length, short reads, invalid magic/version, zero/excessive counts and
impossible descriptor lower bounds are rejected before native parsing.
The host filesystem regression verifies these failures, re-admission of restored
bytes and unchanged caller offset. The Android instrumentation additionally
passes a synthetic zero-tensor file of the correct declared length before the
normal offline inference. This is not a full parser, an integrity rehash, a
protection against arbitrary concurrent same-UID writes, or ordinary APK
integration. The host regression passed; new native/Android CI remains pending.

### Isolated-process descriptor transport acceptance

The disposable Android fixture now binds a non-exported `isolatedProcess` service
and transfers only a read-only ParcelFileDescriptor and the existing numeric
admission limits over Binder. A serial worker invokes the same native engine;
the instrumentation checks different UID/PID, denied INTERNET permission,
correlated replies, malformed/missing descriptor and RAM rejection, actual
output and caller descriptor ownership. After real inference it requests death
of the isolated fixture process and checks Binder death while the caller remains
alive. The termination probe is test-only and is not included in the product APK.
Transport errors are not accepted as negative inference results. The existing
host/Android token comparison is unchanged. Android SDK/NDK are unavailable
locally; the actual IPC, isolation and crash test require the new hosted run.
No production service, arbitrary prompt, model lifecycle or hard RAM guarantee
is claimed.

### Explicit recovery of the isolated fixture session

Binder death, disconnection, null binding, send failure and reply timeout
invalidate the fixture session. The single-request gate rejects unsolicited,
late and duplicate replies and wakes a pending wait on failure instead of
waiting for its 310-second deadline. It does not retry or silently rebind a
request. The Android regression closes the dead client, opens a new explicit
binding and a fresh read-only descriptor, and requires identical actual token
output; the old session must reject further requests. Host JVM regression
covers correlation, duplicate/late replies, death wakeup, timeout and fresh
session creation. It passed locally on JDK 21 targeting Java 17; the new
Android recovery test still requires hosted CI. This remains a disposable
fixture, not automatic production recovery or a normal APK inference service.

### Reserve directory entries before staging

The model manager's existing 4096-entry inventory/recovery ceiling also bounds
new imports. Before creating a partial, reserve its temporary name and its
possible final hardlink; each other active import in the same root also reserves
one possible publication name. Creation and release are serialized. A published
but not yet released import is conservatively counted again. This avoids making
inventory and crash recovery inaccessible through normal concurrent imports,
including death between link and unlink. At capacity, even a duplicate import
is rejected before copying; remove an existing model to free space. Existing
files remain untouched. This is a same-process admission rule, not a bound on
external/same-UID writers or on the initial Java directory enumeration memory.
Local JDK 21 filesystem regression targeting Java 17 reproduced the old failure
and passed the new boundary, overlapping reservations, cleanup and independent
root checks. Android JUnit and APK CI remain separate.

### Cancellable inventory and refresh after import errors

Inventory scans check cancellation before filesystem access, after the directory
listing, between entries and before returning a snapshot. A canceled scan throws
an explicit interruption rather than returning an empty or partial successful
inventory. The native manager clears previously displayed model rows when a
refresh starts, and leaves no actionable stale rows if refresh fails or is
canceled. An import error triggers a new inventory/recovery scan: a final
hardlink may already have been created before temporary-name cleanup failed.
This does not turn an import error into success, or remove a published model.
Filesystem calls themselves remain cooperative, not interruptible on demand.
Local JDK 21 filesystem checks targeting Java 17 passed; Android UI and hosted
JUnit/normal APK checks require CI.

### Shared bounded CPU text generation

The production source directory now contains a reusable text-request policy and
llama.cpp decoder, exercised by the existing isolated native acceptance rather
than an independent fixture-only generation implementation. A caller must first
verify its private model descriptor and separately admit model memory. The plain
text request is limited to 16 KiB, context to 32–2048 tokens, output to 1–256
tokens and CPU threads to 1–4. The tokenizer's signed required count is validated
before negation/allocation; prompt tokens plus reserved output must fit the
context. Prompt batches are at most 32 tokens, with one new context and greedy
sampler per request. User-supplied special-token spelling is not interpreted.
Raw output is bounded to 64 KiB and each piece to 4096 bytes; oversized pieces
fail rather than truncate. Cancellation, invalid tokens, nonfinite logits and
native decode errors discard the whole result. Output bytes are not yet a Java
string or a provider response; a future transport must handle UTF-8 boundaries.
These are request ceilings, not architecture-aware RAM estimates. No new APK
entry point, model loading, chat template or provider is exposed. Host C++17
policy tests passed (23 assertions); the real long-prompt/multi-batch and context
rejection paths are added to the existing host/ARM64 fixture CI, not verified
locally.

### Strict UTF-8 text boundary

The shared request policy now rejects malformed standard UTF-8 and embedded NUL
before tokenization. The decoder validates the complete assembled output rather
than individual token pieces, since a Unicode scalar can span multiple tokens.
Overlong encodings, surrogate encodings, out-of-range scalars and incomplete
trailing sequences fail the whole request; empty output remains allowed. No
replacement or silent truncation is performed, so a token limit that cuts a
multibyte character can cause an explicit failure. Standard UTF-8 is not JNI
modified UTF-8: a future product transport still needs explicit UTF-16 or a
length-delimited byte-array conversion, not NewStringUTF on arbitrary model text.
Local C++17 boundary regression reproduced malformed prompt admission and passed
with the corrected policy; hosted engine and ARM64 verification remains pending.

### Bounded JNI byte transport

The reusable native JNI boundary transfers standard UTF-8 as Java byte arrays,
not JNI modified UTF-8 strings. The request size is checked before copying
(16 KiB maximum), malformed sequences and NUL are rejected, and output is
limited to 64 KiB before allocating a Java array. An empty output is valid.
The isolated smoke APK now passes its fixed synthetic prompt through this
boundary and receives its ASCII token/hex receipt through the same byte-array
transport. This does not yet expose a user-facing provider or ship an engine in
the ordinary APK. A future Java text caller must use strict UTF-8 encoding and
decoding, not silent replacement of malformed UTF-16 or UTF-8.
The independent host JNI test exercises the actual JVM array calls with
supplementary Unicode, malformed input, NUL and exact size limits; the Android
fixture still needs fresh hosted inference verification.

### Strict Java text codec

The shared APK source now includes a pure-Java codec used by the isolated
fixture before and after the JNI byte-array boundary. It rejects null, empty
or oversized prompts, embedded NUL and malformed UTF-16 (including lone
surrogates); the encoded byte count, not the Java character count, determines
the 16 KiB limit. It rejects null, malformed UTF-8, NUL and outputs exceeding
64 KiB; an empty output is valid. Charset conversion reports errors rather
than substituting characters. Invalid text is a transport error, not an
inference result. The host Java 17-targeted acceptance covers 28 cases.
The fixture consumes the same source; the normal APK still has no engine or
user-facing provider. Fresh hosted fixture verification remains required.

### Shared isolated reply gate

The fixture uses the same pure-Java reply gate as the normal APK source tree.
Within a connection, request IDs must increase strictly and remain positive;
repeated IDs or integer wraparound cannot accept stale replies. Only one
caller can await a pending reply. A successful offer transfers ownership to
the gate, a successful await transfers it to the caller, and connection
failure discards a queued reply exactly once (the Android client recycles the
Message). Rejected offers remain the sender's responsibility. The disposal
callback must not block, throw or reenter the gate. This prevents a second
waiter from consuming or invalidating the first request. The old gate
reproduced stale reply acceptance after reuse of an ID; the new Java 17 host
acceptance passed 30 correlation, ownership and lifecycle assertions.
The ordinary APK still does not ship native inference; fresh Android
instrumentation and full policy checks remain required.

### Isolated reply timeout and cancellation

Once a caller starts waiting, a reply offered after its monotonic deadline is
rejected even if the waiting thread has not reacquired the monitor. A reply
accepted before the deadline may still be delivered when that thread resumes.
An interrupted waiter fails the session and discards any queued reply exactly
once rather than delivering it. The caller retains ownership of rejected
replies; reconnect explicitly after session failure. This is a shared Java IPC
contract exercised by the fixture, not evidence of production APK inference.

### Advisory model memory screening in the native manager

Each inventory refresh now shows an advisory RAM status per stored model, using
one Android MemoryInfo snapshot for the whole list. The file size plus a fixed
512 MiB example working allowance must fit after protecting the larger of
256 MiB and the OS low-memory threshold. Invalid snapshots are unknown, and an
OS low-memory signal overrides an otherwise sufficient budget. Subtraction
avoids integer overflow. This is only a conservative sample budget comparison,
not an architecture-aware estimate of KV cache, runtime allocations, mapped
pages or actual device fit. It neither blocks importing nor authorizes loading;
no engine or provider has been activated. The same layout is used on phone and
tablet. Local Java 17-targeted host acceptance passed 18 boundary checks;
Android rendering and fresh hosted CI are not yet verified.

### Shared CPU model load and ownership boundary

The shared `CpuTextModel` entry used by the isolated fixture first checks a
trusted RAM budget (minimum 256 MiB protected reserve), regular read-only
descriptor, exact size, bounded GGUF header, and cancellation/deadline. The
engine is CPU-only, without mmap; it rejects encoder or non-decoder models.
The RAII object holds the borrowed file until after model destruction. The
caller owns the verified immutable source, initialized backend, stop state and
exclusive descriptor offset for the lifetime of the model. This does not
reserve RAM, guarantee architecture compatibility or interrupt arbitrary
native allocations. The ordinary APK still does not activate the engine.
The host admission regression uses real temporary descriptors; the isolated
host and translated ARM64 fixture exercise actual engine loading and decoding
through the same loader, including a pre-canceled request.

### Shared native JNI request entry (fixture-wired, not shipped)

`GgufNativeInference` and `gguf_native_inference.cpp` provide the ordinary APK source tree's internal one-shot CPU text interface. The isolated fixture links and calls the exact JNI entry, checks rejection paths and compares its actual UTF-8 output against the independently generated token/hex receipt. The process-local gate admits one request at a time, rejects nonpositive/reused IDs and timeouts beyond five minutes, and linearizes cancellation against final publication after the model/context/backend have been freed. Cancellation is cooperative and only applies to an active ID; a future service must separately handle queued/pre-start requests and process death. The native caller still owns the verified descriptor and trusted RAM budget. No model URI or path is accepted. The library is not yet included in the ordinary APK, and the provider and product service are not connected.

### Separate product native target

The ARM64 acceptance build now creates `libsimpleoffice_gguf.so` from the product JNI
source only, independently of `libgguf_smoke.so`. Both consume the same CPU-only
CMake options and verified staged upstream source. The build checks both ELF ABIs,
16 KiB load alignment and distinct JNI exports; the disposable fixture APK must
contain both exact hashed libraries (receipt schema v2). The isolated service
loads the product library explicitly before calling its JNI entry. This tests the
intended native product binary without packaging any fixture-only JNI in it.
The ordinary APK Gradle staging, transitive license/SBOM review, product service
and provider integration are still required; no shipping inference claim.

The native staging gate requires exactly one defined, globally bound, default- or
protected-visible function symbol for each product JNI entry. Undefined imports,
data symbols, weak or hidden entries and duplicate entries cannot satisfy the
export check. The existing fixture/product separation check remains in place.
Seven locally compiled host ELF variants exercised the shell gate (three false
accepts on the predecessor, all expected results after the fix); this is not
an ARM64 or Android inference result.

### End-to-end IPC reply deadline (2026-12-31)

The shared reply gate now starts its monotonic timeout at request admission,
before `Messenger.send`, rather than restarting the budget in `await`.
A reply offered after that deadline is rejected without taking ownership;
a buffered reply not consumed before expiry is discarded exactly once. An
expired or interrupted connection remains permanently failed. This bounds
reply acceptance, not the duration of a blocked Binder send or the native
engine itself; the fixture still uses its separate native deadline. No
shipping APK inference or provider activation is implied.

### Strict GGUF acceptance receipt metadata (2027-01-01)

The build receipt reader now enforces the exact v2 field set and the same
fixed metadata as the writer. Duplicate JSON keys (including nested keys),
unknown or missing fields, wrong provenance/license/toolchain values and
noncanonical source-tree or binary digest strings are rejected before APK
verification or final receipt generation. Existing staged model and ELF
hash comparisons and instrumentation checks remain in force. The source-tree
and host/converter hash strings are format-checked, not independently
re-derived from binaries during finalization; the receipt is not a signature.
Local synthetic ZIP and receipt regression tests passed; this does not
establish actual Android inference or a shipping APK.

### Generated-text receipt validation (2027-01-01)

The receipt parser now matches the native complete-response UTF-8 contract.
Token IDs must use canonical decimal spelling (0–511), and the decoded hex
must be valid UTF-8 without NUL. Matching malformed host and instrumentation
markers no longer produce an acceptance receipt. The dedicated GGUF workflow
also triggers on and runs the receipt metadata regression module. Five local
synthetic receipt test methods passed; native Android inference remains a
separate hosted acceptance requirement.

### Bounded regular-file receipt reads (2027-01-02)

Host, build and instrumentation text inputs must be regular files. Named
pipes are rejected instead of blocking the acceptance process. The opened
file descriptor is checked and the actual read is capped at the configured
limit plus one byte, so growth after a size check cannot bypass the limit.
ASCII and universal-newline behavior is unchanged. No engine, provider or
APK acceptance claim follows from these parser checks.

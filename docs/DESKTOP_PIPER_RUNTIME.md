# Linux AppImage: separate Piper runtime

The PyInstaller backend is not CPython's command-line interpreter; invoking it
as `sys.executable -m venv` simply starts the embedded application again.
The x86-64 Linux Electron build therefore packages a minimal ordinary CPython
seed of the same version, separate from the frozen backend. Its standard
library, interpreter and Python shared libraries are copied without unrelated
site-packages; the exact file hashes, version and CPython redistribution license
are inside `resources/backend/piper-python`. The build actually creates a venv
from the seed and checks pip, SSL, ctypes and SQLite. Other OS and Android
packages do not use this seed.

On the first AppImage launch, the existing optional-component job installs
Piper 1.8.0 and all its already pinned wheels into a private, persistent
virtual environment. The build seed is verified and copied out of the
temporary AppImage mount. Downloads are restricted to the existing pinned PyPI
wheel URLs, require exact lengths and SHA-256, and pip installs offline from
that temporary wheelhouse without dependency resolution. No sudo, system
Python, source compilation, or global package installation is needed.
The engine download needs internet once and enough space (allow at least
428 MiB for the seed, wheels and staged runtime); failure does not block the
application. One automatically queued attempt per data directory is recorded;
an explicitly cancelled job is never silently restarted. The administrator
can retry through Optional Components. An existing host installation is left untouched; the actual AppImage always
selects its own verified managed Piper. An unrelated executable with the same
name cannot suppress provisioning or shadow working managed speech. On other
installation types, intentional host resolution remains unchanged. Previously
working managed speech is reused. The Linux DEB can use the same seed through explicit setup.

No model is downloaded, selected or played automatically. Users choose their
German/English voice in the existing model setup and preserve separate
Reader/Mail/Kids settings. The runtime installer does not change application
documents or accounts. Piper remains a separately downloaded GPL-3.0-or-later
component; its fixed source, dependency versions, wheel file hashes and license
are in the existing `app/optional_piper_runtime.py` manifest. The bundled
CPython seed is derived from the same build CPython, records its exact patch
version and file hashes in `runtime.json`, and includes the CPython license.
The desktop CI separately inventories this seed from the **exact tested
AppImage**, with the AppImage SHA-256, CPython version, manifest and license
hashes, and the actual bundled ensurepip wheel/version/hash. The JSON and XML
CycloneDX 1.6 documents are validated and uploaded as
`simpleoffice4me-linux-piper-seed-sbom`. This is a scoped inventory, not a
second copy of the application-dependency SBOM. The Piper wheels and voice
models are downloaded separately and are not represented as bundled files.
This CI artifact is not yet a separately attached public Preview asset.

The packaged Linux acceptance starts the exact distributable AppImage,
verifies the existing document/OCR path, waits for first-start Piper engine
installation, explicitly downloads and activates the verified German voice in
the disposable profile, asks the ordinary authenticated speech endpoint for a
dynamic German prompt and requires a nonempty WAV and private/no-store response.
After stopping the application, the persistent Piper CLI must still execute.
The SHA-256 of the AppImage is checked before and after the acceptance and the
same artifact is uploaded. An unrelated synthetic executable named Piper is
placed first on PATH for this test and must never be invoked. No physical listening or Internet-independent
initial download is claimed.

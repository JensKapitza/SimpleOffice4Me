"""Load the signed APK's private native Piper bundle via Chaquopy."""
from __future__ import annotations

import ctypes
import os
import shutil
import tarfile
import tempfile
import threading
from pathlib import Path, PurePosixPath

from . import android_piper_backend

_ASSET = "android-piper/espeak-data-v1.bundle"
_REQUIRED = {"phondata", "phonindex", "phontab", "intonations", "de_dict", "en_dict"}
_PCM = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t)
_STOP = ctypes.CFUNCTYPE(ctypes.c_int)
_MAX_ASSET_FILES = 2000
_MAX_ASSET_BYTES = 64 * 1024 * 1024
_INSTALL_LOCK = threading.Lock()


def _unpack_espeak(archive: Path, target: Path) -> None:
    seen: set[str] = set()
    total = 0
    with tarfile.open(archive, "r|gz") as packed:
        for member in packed:
            path = PurePosixPath(member.name)
            if (not path.parts or path.parts[0] != "espeak-ng-data"
                    or ".." in path.parts or path.is_absolute()):
                raise ValueError("Invalid bundled eSpeak data path")
            if member.isdir():
                continue
            if (not member.isreg() or member.name in seen
                    or len(seen) >= _MAX_ASSET_FILES or member.size > _MAX_ASSET_BYTES - total):
                raise ValueError("Invalid bundled eSpeak data entry")
            total += member.size
            seen.add(member.name)
            destination = target.joinpath(*path.parts)
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            data = packed.extractfile(member)
            if data is None:
                raise ValueError("Bundled eSpeak data is incomplete")
            with data, destination.open("xb") as output:
                shutil.copyfileobj(data, output, length=64 * 1024)
    if not all((target / "espeak-ng-data" / name).is_file() for name in _REQUIRED):
        raise ValueError("Bundled eSpeak data is incomplete")


def _asset_dir(context, jclass) -> Path:
    # Private to this installation, not Android shared storage or the web
    # document tree. Include APK version so an upgrade cannot reuse old data.
    package = context.getPackageManager().getPackageInfo(context.getPackageName(), 0)
    revision = package.getLongVersionCode() if hasattr(package, "getLongVersionCode") else package.versionCode
    root = Path(str(context.getNoBackupFilesDir().getAbsolutePath())) / "simpleoffice-piper"
    root.mkdir(mode=0o700, exist_ok=True)
    target = root / str(revision)
    with _INSTALL_LOCK:
        if all((target / "espeak-ng-data" / f).is_file() for f in _REQUIRED):
            return target
        if target.exists():
            raise ValueError("Incomplete Android Piper data")
        with tempfile.TemporaryDirectory(prefix="stage-", dir=root) as work:
            staging = Path(work)
            archive = staging / "espeak.tar.gz"
            incoming = context.getAssets().open(_ASSET)
            try:
                java_file = jclass("java.io.File")(str(archive))
                jclass("java.nio.file.Files").copy(incoming, java_file.toPath())
            finally:
                incoming.close()
            payload = staging / "assets"
            payload.mkdir(mode=0o700)
            _unpack_espeak(archive, payload)
            os.rename(payload, target)
    return target


def register_apk_provider(document_root: Path, *, required: bool = False) -> bool:
    """Register from the installed package; ordinary APKs may omit Piper."""
    from java import jclass

    context = jclass("com.chaquo.python.Python").getPlatform().getApplication()
    # Load only the named package-installed ELF from Android's linker
    # namespace, never an executable copied into the writable app home.
    installed = Path(str(context.getApplicationInfo().nativeLibraryDir)) / "libsimpleoffice_piper.so"
    if not installed.is_absolute() or not installed.is_file():
        if required:
            raise RuntimeError("piper_native_library_not_extracted")
        return False
    # Open the fixed asset through AssetManager, rather than relying on how
    # Chaquopy converts Java String[] entries during directory enumeration.
    try:
        context.getAssets().open(_ASSET).close()
    except Exception as exc:
        raise RuntimeError("piper_espeak_asset_unavailable") from exc
    try:
        library = ctypes.CDLL(str(installed))
        library.simpleoffice_piper_abi.argtypes = []
        library.simpleoffice_piper_abi.restype = ctypes.c_int
        abi = library.simpleoffice_piper_abi()
        synth = library.simpleoffice_piper_render
    except (OSError, AttributeError) as exc:
        raise RuntimeError("piper_native_linker_or_symbol_error") from exc
    if abi != 1:
        raise RuntimeError(f"piper_native_abi_mismatch:{abi}")
    synth.argtypes = [ctypes.c_char_p] * 4 + [_PCM, _STOP]
    synth.restype = ctypes.c_int
    try:
        path = _asset_dir(context, jclass)
    except Exception as exc:
        raise RuntimeError("piper_espeak_data_initialization_failed") from exc

    # Accept only models installed through the existing checksum-verified,
    # explicit download controls, not arbitrary local ONNX files.
    from .kids_piper_assets import installed_model as german_model

    def accepts(model: Path) -> bool:
        allowed = german_model(document_root)
        return bool(allowed and Path(allowed) == model)

    def render(text, model, config, emit, stopped):
        if not accepts(model) or stopped():
            return False
        callback_error = []

        @_PCM
        def pcm(rate, address, count):
            if not address or not 0 < count <= 8192:
                return 0
            try:
                return int(emit(rate, ctypes.string_at(address, count)))
            except (OSError, ValueError, RuntimeError) as exc:
                callback_error.append(exc)
                return 0

        @_STOP
        def cancelled():
            return int(stopped())

        rendered = synth(text, os.fsencode(model), os.fsencode(config), os.fsencode(path),
                         pcm, cancelled)
        if callback_error:
            raise callback_error[0]
        return rendered == 1

    android_piper_backend.register_provider(render, accepts=accepts)
    return True

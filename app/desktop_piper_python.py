"""Private, relocatable CPython seed for the frozen Linux desktop Piper venv.

The frozen backend is not an ordinary Python interpreter. Copy the build
interpreter's standard library and shared Python library, not site-packages,
and seed a persistent private base before creating the ordinary venv.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import sysconfig

SUPPORTED = {(3, 12), (3, 14)}
MANIFEST = "runtime.json"


def bundle_path() -> Path | None:
    if not getattr(sys, "frozen", False) or not sys.platform.startswith("linux"):
        return None
    bundle = Path(sys.executable).resolve().parent / "piper-python"
    if bundle.is_dir() and not bundle.is_symlink() and (bundle / MANIFEST).is_file():
        return bundle
    return None


def first_start_enabled() -> bool:
    """Only an actual AppImage launch queues the default engine automatically."""
    return bool(os.environ.get("APPIMAGE") and bundle_path() is not None)


def _digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _files(root: Path) -> dict[str, str]:
    files = {}
    for entry in sorted(root.rglob("*")):
        relative = entry.relative_to(root).as_posix()
        if relative == MANIFEST:
            continue
        mode = entry.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise ValueError("Non-regular Python seed file")
        files[relative] = _digest(entry)
    return files


def build_seed(destination: Path) -> Path:
    """Build from the same supported CPython as the desktop backend."""
    if sys.version_info[:2] not in SUPPORTED:
        raise ValueError("Desktop Piper requires CPython 3.12 or 3.14")
    prefix = Path(sys.base_prefix)
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    stdlib = Path(sysconfig.get_path("stdlib"))
    executable = Path(getattr(sys, "_base_executable", sys.executable)).resolve(strict=True)
    if destination.exists():
        raise ValueError("Python seed destination already exists")
    (destination / "bin").mkdir(parents=True)
    shutil.copy2(executable, destination / "bin" / "python")
    ignore = shutil.ignore_patterns("site-packages", "dist-packages", "__pycache__", "test", "tests")
    shutil.copytree(stdlib, destination / "lib" / f"python{version}", ignore=ignore)
    # Copy the real shared libraries under their actual and SONAME names.
    for library in sorted((prefix / "lib").glob("libpython*.so*")):
        if library.is_file():
            shutil.copy2(library.resolve(strict=True), destination / "lib" / library.name)
    license_file = destination / "lib" / f"python{version}" / "LICENSE.txt"
    if not license_file.is_file():
        for candidate in (prefix / "LICENSE.txt", prefix / "LICENSE"):
            if candidate.is_file():
                shutil.copy2(candidate, license_file)
                break
    if not license_file.is_file():
        raise ValueError("CPython redistribution license missing")
    metadata = {"schema": 1, "version": version, "python_version": sys.version.split()[0],
                "files": _files(destination)}
    (destination / MANIFEST).write_text(json.dumps(metadata, sort_keys=True) + "\n", encoding="utf-8")
    return destination


def verified_seed(root: Path, *, expected_version: str) -> bytes:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Unsafe Python seed directory")
    manifest = root / MANIFEST
    if manifest.is_symlink() or manifest.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Invalid Python seed inventory")
    raw = manifest.read_bytes()
    metadata = json.loads(raw)
    if (metadata.get("schema") != 1 or metadata.get("version") != expected_version
            or metadata.get("files") != _files(root)
            or not os.access(root / "bin" / "python", os.X_OK)):
        raise ValueError("Desktop Python seed integrity mismatch")
    return raw


def persist_seed(bundle: Path, components: Path, stage: Path, *, expected_version: str) -> Path:
    """Persist the interpreter outside the AppImage mount for later launches."""
    raw = verified_seed(bundle, expected_version=expected_version)
    tag = hashlib.sha256(raw).hexdigest()[:20]
    target = components / f"piper-python-{expected_version}-{tag}"
    if target.exists() or target.is_symlink():
        if verified_seed(target, expected_version=expected_version) != raw:
            raise ValueError("Existing Python seed differs")
        return target
    source = stage / "python-seed"
    shutil.copytree(bundle, source)
    if verified_seed(source, expected_version=expected_version) != raw:
        raise ValueError("Copied Python seed differs")
    os.replace(source, target)
    return target


def child_environment(base: Path) -> dict[str, str]:
    """Do not leak the PyInstaller DLL/stdlib search path to ordinary Python."""
    env = os.environ.copy()
    for name in ("PYTHONHOME", "PYTHONPATH", "PYTHONSTARTUP", "PYTHONUSERBASE",
                 "VIRTUAL_ENV", "LD_PRELOAD", "LD_LIBRARY_PATH_ORIG"):
        env.pop(name, None)
    for name in tuple(env):
        if name.startswith("PIP_"):
            env.pop(name, None)
    env.update(LD_LIBRARY_PATH=str(base / "lib"), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
               PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1", ORT_DISABLE_TELEMETRY="1")
    return env


def prepare_venv_launcher(venv: Path, base: Path) -> None:
    """Keep the original venv executable while giving every use clean loader paths."""
    python = venv / "bin" / "python"
    real = python.with_name("python-real")
    python.rename(real)
    # The base and venv are siblings in components after the atomic promotion.
    # No absolute AppImage mount path and no user-configurable shell input.
    if not base.name.startswith("piper-python-") or not all(c.isalnum() or c in ".-" for c in base.name):
        raise ValueError("Unexpected Python base directory")
    python.write_text(
        '#!/bin/sh\n'
        'HERE=$(CDPATH= cd -P "$(dirname "$0")" && pwd) || exit 126\n'
        'unset PYTHONHOME PYTHONPATH PYTHONSTARTUP PYTHONUSERBASE VIRTUAL_ENV LD_PRELOAD LD_LIBRARY_PATH_ORIG\n'
        f'export LD_LIBRARY_PATH="$HERE/../../{base.name}/lib" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 ORT_DISABLE_TELEMETRY=1\n'
        'exec "$HERE/python-real" "$@"\n', encoding="utf-8")
    python.chmod(0o700)

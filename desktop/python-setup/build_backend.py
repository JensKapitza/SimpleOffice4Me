#!/usr/bin/env python3
"""Build the SimpleOffice4Me Python backend for the Electron desktop package."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import venv
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BUILD_VENV = HERE / ".build-venv"
DIST = HERE / "dist"
WORK = HERE / "build"
ENTRY = HERE / "runtime_entry.py"


def python_in_venv() -> Path:
    if os.name == "nt":
        return BUILD_VENV / "Scripts" / "python.exe"
    return BUILD_VENV / "bin" / "python"


def is_intel_macos(system: str, machine: str) -> bool:
    return system == "darwin" and machine.casefold() in {"x86_64", "amd64"}


def backend_install_args(intel_macos: bool) -> tuple[str, str]:
    # Current ONNX wheels are not published for Intel macOS. Leave RapidOCR
    # optional on this build instead of downgrading native dependencies.
    return ("--no-binary=cryptography", str(REPO)) if intel_macos else (
        "--only-binary=cryptography", f"{REPO}[ocr]"
    )



def build_environment() -> dict[str, str]:
    """Use UTF-8 for all build subprocesses, including PyInstaller isolation."""
    environment = os.environ.copy()
    environment["PYTHONUTF8"] = "1"
    environment["PYTHONIOENCODING"] = "utf-8"
    if is_intel_macos(sys.platform, platform.machine()):
        environment["OPENSSL_STATIC"] = "1"
    return environment


def run(*args: str) -> None:
    print("+", " ".join(args), flush=True)
    subprocess.run(args, cwd=REPO, env=build_environment(), check=True)


def add_data(source: Path, destination: str) -> str:
    separator = ";" if os.name == "nt" else ":"
    return f"{source}{separator}{destination}"


def main() -> None:
    if sys.version_info < (3, 12):
        raise SystemExit("Desktop-Build benötigt Python 3.12 oder neuer.")
    if not ENTRY.is_file() or not (REPO / "pyproject.toml").is_file():
        raise SystemExit("Build muss aus einem vollständigen SimpleOffice4Me-Checkout erfolgen.")

    if not python_in_venv().is_file():
        venv.EnvBuilder(with_pip=True, clear=True).create(BUILD_VENV)
    python = str(python_in_venv())
    intel_macos = is_intel_macos(sys.platform, platform.machine())
    if intel_macos:
        openssl = Path(os.environ.get("OPENSSL_DIR", "")) if os.environ.get("OPENSSL_DIR") else None
        if not openssl or not all((openssl / "lib" / library).is_file()
                                 for library in ("libssl.a", "libcrypto.a")):
            raise SystemExit("Intel-macOS-Build benötigt statisches OpenSSL 3; OPENSSL_DIR setzen.")

    run(python, "-m", "pip", "install", "--upgrade", "pip")
    # A source-built cryptography extension may link against runner OpenSSL, while
    # PyInstaller bundles a different libssl. Require a self-contained wheel.
    run(python, "-m", "pip", "install", *backend_install_args(intel_macos))
    if intel_macos:
        binding = subprocess.check_output(
            [python, "-c", "from cryptography.hazmat.bindings import _rust; print(_rust.__file__)"],
            text=True,
        ).strip()
        linked = subprocess.check_output(["otool", "-L", binding], text=True)
        if any("libssl." in line or "libcrypto." in line for line in linked.splitlines()[1:]):
            raise SystemExit("Intel-macOS-cryptography darf OpenSSL nicht dynamisch verlinken.")
    run(python, "-m", "pip", "install", "-r", str(HERE / "requirements-build.txt"))

    shutil.rmtree(DIST, ignore_errors=True)
    shutil.rmtree(WORK, ignore_errors=True)
    DIST.mkdir(parents=True, exist_ok=True)

    command = [
        python, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        # Frozen Python ignores normal interpreter environment flags on Windows.
        "--python-option", "X utf8",
        "--name", "simpleoffice-python",
        "--distpath", str(DIST),
        "--workpath", str(WORK),
        "--specpath", str(WORK),
        "--paths", str(REPO),
        "--collect-submodules", "app",
        "--collect-submodules", "tools",
        "--collect-data", "app",
        "--collect-all", "aiohttp",
        # ReportLab barcode widgets import their implementations dynamically.
        "--collect-submodules", "reportlab.graphics.barcode",
        "--collect-data", "reportlab",
        # OCR is optional; the Intel package cannot load distribution-native
        # ONNX. All existing platforms still bundle the lazy imports.
        *([] if intel_macos else [
            "--collect-all", "rapidocr",
            "--collect-all", "onnxruntime",
        ]),
        "--add-data", add_data(REPO / "templates", "templates"),
        "--add-data", add_data(REPO / "static", "static"),
        str(ENTRY),
    ]
    run(*command)

    binary = DIST / ("simpleoffice-python.exe" if os.name == "nt" else "simpleoffice-python")
    if not binary.is_file():
        raise SystemExit(f"PyInstaller-Binary fehlt: {binary}")
    if sys.platform.startswith("linux") and platform.machine().casefold() in {"x86_64", "amd64"}:
        run(python, str(HERE / "build_piper_python.py"), str(DIST / "piper-python"))
    print(f"Desktop-Backend gebaut: {binary}")


if __name__ == "__main__":
    main()

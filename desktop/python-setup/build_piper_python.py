#!/usr/bin/env python3
"""Stage and smoke-test the ordinary Linux CPython alongside the frozen backend."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
seed = runpy.run_path(str(ROOT / "app" / "desktop_piper_python.py"))


def build(destination: Path) -> None:
    seed["build_seed"](destination)
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    seed["verified_seed"](destination, expected_version=version)
    env = seed["child_environment"](destination)
    python = destination / "bin" / "python"
    with tempfile.TemporaryDirectory(prefix="piper-seed-test-", dir=destination.parent) as tmp:
        venv = Path(tmp) / "venv"
        subprocess.run([str(python), "-I", "-B", "-m", "venv", str(venv)], check=True, env=env, timeout=90)
        subprocess.run([str(venv / "bin" / "python"), "-I", "-B", "-m", "pip", "--version"],
                       check=True, env=env, timeout=30)
        subprocess.run([str(venv / "bin" / "python"), "-I", "-B", "-c",
                        "import ssl, ctypes, sqlite3, sys; assert sys.prefix != sys.base_prefix"],
                       check=True, env=env, timeout=30)
    seed["verified_seed"](destination, expected_version=version)
    print("simpleoffice_desktop_piper_python_seed=pass", flush=True)


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve())

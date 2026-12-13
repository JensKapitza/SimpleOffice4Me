"""Exercise the shipped PhasePack encoder without starting the application."""
from pathlib import Path
import os
import runpy
import subprocess
from unittest.mock import patch


def main():
    root = Path(__file__).resolve().parents[1]
    codec = runpy.run_path(str(root / "app/simpleoffice_file_zstd.py"))
    binary = codec["encoder"]()
    if binary is None:
        raise SystemExit("zstd CLI missing from the built image")

    layout = b"SimpleOffice4Me PhasePack container smoke\n" * 256
    encoded = codec["encode"](layout, binary)
    if not encoded or len(encoded) >= len(layout):
        raise SystemExit("PhasePack Zstd did not encode the fixture")
    decoded = subprocess.run(
        [binary, "-q", "-d", "-c"],
        input=encoded, capture_output=True, check=True, timeout=5,
    ).stdout
    if decoded != layout:
        raise SystemExit("PhasePack Zstd round trip changed the fixture")

    # Invalid sizes must be rejected before starting an external process.
    with patch("subprocess.run", side_effect=AssertionError("invalid layout spawned encoder")):
        for invalid in (b"short", b"x" * (codec["MAX_LAYOUT"] + 1)):
            if codec["encode"](invalid, binary) is not None:
                raise SystemExit("PhasePack Zstd accepted an invalid layout size")
    # A configured executable that cannot be started must leave the fallback usable.
    if codec["encode"](layout, os.devnull) is not None:
        raise SystemExit("PhasePack Zstd accepted an unusable executable")
    print("simpleoffice_container_phasepack_zstd=pass")
    print("simpleoffice_container_phasepack_zstd_negative=pass")


if __name__ == "__main__":
    main()

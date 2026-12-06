"""Bind the approved NDK-built sodium archive in PyNaCl's CFFI extension."""
import argparse
from pathlib import Path

SOURCE = 'ffi.set_source("_sodium", "\\n".join(source), libraries=libraries)'
REPLACEMENT = '''# Explicit compiler inputs: cibuildwheel replaces Android CFLAGS/LDFLAGS.
import os as _os
from pathlib import Path as _Path
_sodium = _Path(_os.environ["SIMPLEOFFICE_ANDROID_SODIUM_PREFIX"]).resolve(strict=True)
_header = _sodium / "include" / "sodium.h"
_archive = _sodium / "lib" / "libsodium.a"
if not _header.is_file() or not _archive.is_file():
    raise RuntimeError("approved static sodium build is incomplete")
ffi.set_source(
    "_sodium",
    "\\n".join(source),
    include_dirs=[str(_header.parent)],
    extra_objects=[str(_archive)],
    extra_link_args=["-Wl,-z,max-page-size=16384"],
)
'''


def prepare(source_dir: Path) -> None:
    binding = source_dir / "src/bindings/build.py"
    source = binding.read_text(encoding="utf-8")
    if source.count(SOURCE) != 1:
        raise ValueError("unexpected PyNaCl binding source; check the pinned release")
    binding.write_text(source.replace(SOURCE, REPLACEMENT), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_dir", type=Path)
    prepare(parser.parse_args().source_dir)

"""Pack a local file, optionally with a known producer's non-secret generator state."""
import argparse
from pathlib import Path

from app.simpleoffice_file import LIMIT, pack
from app.simpleoffice_file_generators import GeneratorHint

FAMILIES = {"xorshift32": 1, "lcg32": 2}


def _write_new_archive(archive: Path, packed: bytes):
    target = archive.open("xb")
    try:
        with target:
            if target.write(packed) != len(packed):
                raise OSError("incomplete archive write")
    except OSError:
        archive.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("archive", type=Path, help="New .simpleoffice-phasepack output file")
    parser.add_argument("--generator", choices=FAMILIES)
    parser.add_argument("--first-word", type=lambda value: int(value, 0),
                        help="Initial output word at byte zero, decimal or 0xhex; not a secret")
    args = parser.parse_args()
    if (args.generator is None) != (args.first_word is None):
        parser.error("--generator and --first-word must be supplied together")
    try:
        hint = None if args.generator is None else GeneratorHint(FAMILIES[args.generator], args.first_word)
        if not args.source.is_file():
            raise ValueError("source must be an existing regular file")
        with args.source.open("rb") as source:
            data = source.read(LIMIT + 1)
        packed = pack(data, args.source.name, generator_hint=hint)
        _write_new_archive(args.archive, packed)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not create PhasePack: {error}\n")


if __name__ == "__main__":
    main()

"""Write a reproducible ZIP of the standalone Debian station runtime."""
from argparse import ArgumentParser
import hashlib
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile, ZipInfo


RUNTIME = (
    "STANDALONE.md", "alsa_chime.py", "camera_config_store.py", "camera_plan.py", "csi_snapshot.py",
    "device_event_codec.py", "door.example.toml", "door_gpio.py", "floor.example.toml", "floor_access.py", "floor_display_pipe.py", "ring_snapshot.py",
    "import_camera_plan.py", "loopback_test_credentials.py", "ring_ledger.py", "run_station.py", "send_door_ring.py",
    "simpleoffice-intercom-floor.service", "standalone_chime.py", "station_config_file.py",
    "station_receiver.py", "test_run_station.py",
)
PREFIX = "examples/intercom/"
HERE = Path(__file__).resolve().parent


def build(path):
    paths = [(PREFIX + name, HERE / name) for name in RUNTIME]
    paths.append(("LICENSE", HERE.parents[1] / "LICENSE"))
    sources = []
    for name, source in sorted(paths):
        if not source.is_file() or source.is_symlink() or source.stat().st_size > 128_000:
            raise ValueError(f"invalid bundle source: {name}")
        sources.append((name, source.read_bytes()))
    with ZipFile(path, "x", compression=ZIP_STORED) as bundle:
        for name, contents in sources:
            entry = ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            bundle.writestr(entry, contents)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("archive", type=Path)
    path = parser.parse_args().archive
    print(f"{build(path)}  {path.name}")


if __name__ == "__main__":
    main()

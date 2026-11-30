"""Create a secret-free staging overlay in a new ordinary directory, not an SD card."""
from pathlib import Path
import argparse
import hashlib
import json
import shutil


FILES = {
    "station_health.py": "usr/lib/simpleoffice-scanstation/station_health.py",
    "simpleoffice-scanstation-health.service": "usr/lib/systemd/system/simpleoffice-scanstation-health.service",
}


def stage(source: Path, output: Path) -> None:
    output = output.absolute()
    if output == Path(output.anchor) or output.exists() or output.is_symlink():
        raise ValueError("output must be a new staging directory")
    output.mkdir(mode=0o700)
    try:
        manifest = {}
        for filename, target in sorted(FILES.items()):
            dest = output / target
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / filename, dest)
            dest.chmod(0o644)
            manifest[target] = hashlib.sha256(dest.read_bytes()).hexdigest()
        enable = output / "etc/systemd/system/multi-user.target.wants/simpleoffice-scanstation-health.service"
        enable.parent.mkdir(parents=True)
        enable.symlink_to("/usr/lib/systemd/system/simpleoffice-scanstation-health.service")
        (output / "simpleoffice-scanstation.manifest.json").write_text(
            json.dumps({"schema": 1, "files_sha256": manifest}, sort_keys=True) + "\n",
            encoding="ascii",
        )
    except (OSError, ValueError):
        shutil.rmtree(output)
        raise


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    stage(Path(__file__).resolve().parent, args.output)

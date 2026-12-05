"""Create a secret-free staging overlay in a new ordinary directory, not an SD card."""
from pathlib import Path
import argparse
import hashlib
import json
import shutil

from station_health import IMAGE_TARGETS


FILES = {
    "station_health.py": "usr/lib/simpleoffice-scanstation/station_health.py",
    "wifi_capabilities.py": "usr/lib/simpleoffice-scanstation/wifi_capabilities.py",
    "simpleoffice-scanstation-health.service": "usr/lib/systemd/system/simpleoffice-scanstation-health.service",
    "simpleoffice-scanstation-network.service": "usr/lib/systemd/system/simpleoffice-scanstation-network.service",
    "simpleoffice-scanstation-network.timer": "usr/lib/systemd/system/simpleoffice-scanstation-network.timer",
}
BOOT_THEME_DIR = "usr/share/plymouth/themes/simpleoffice-forky"
BOOT_THEME_FILES = ("forky-boot.png", "simpleoffice-forky.plymouth", "simpleoffice-forky.script")


def stage(source: Path, output: Path, image_profile: str | None = None) -> None:
    if image_profile is not None and image_profile not in IMAGE_TARGETS:
        raise ValueError("unrecognized image profile")
    output = output.absolute()
    if output == Path(output.anchor) or output.exists() or output.is_symlink():
        raise ValueError("output must be a new staging directory")
    output.mkdir(mode=0o700)
    try:
        manifest = {}
        files = dict(FILES)
        if image_profile is not None:
            files.update({f"boot-theme/simpleoffice-forky/{name}": f"{BOOT_THEME_DIR}/{name}"
                          for name in BOOT_THEME_FILES})
        for filename, target in sorted(files.items()):
            dest = output / target
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / filename, dest)
            dest.chmod(0o644)
            manifest[target] = hashlib.sha256(dest.read_bytes()).hexdigest()
        if image_profile is not None:
            target = "usr/share/simpleoffice-scanstation/image-profile"
            dest = output / target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(image_profile + "\n", encoding="ascii")
            dest.chmod(0o644)
            manifest[target] = hashlib.sha256(dest.read_bytes()).hexdigest()
        enable = output / "etc/systemd/system/multi-user.target.wants/simpleoffice-scanstation-health.service"
        enable.parent.mkdir(parents=True)
        enable.symlink_to("/usr/lib/systemd/system/simpleoffice-scanstation-health.service")
        timer = output / "etc/systemd/system/timers.target.wants/simpleoffice-scanstation-network.timer"
        timer.parent.mkdir(parents=True)
        timer.symlink_to("/usr/lib/systemd/system/simpleoffice-scanstation-network.timer")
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
    p.add_argument("--image-profile", choices=IMAGE_TARGETS)
    args = p.parse_args()
    stage(Path(__file__).resolve().parent, args.output, args.image_profile)

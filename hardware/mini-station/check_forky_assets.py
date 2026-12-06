"""Read-only asset check for the unprivileged default Plymouth fixture."""
from pathlib import Path

from PIL import Image


def verify_theme(theme):
    if not all((theme / name).is_file() for name in ("simpleoffice-forky.plymouth", "simpleoffice-forky.script")):
        raise ValueError("Incomplete Plymouth theme")
    with Image.open(theme / "forky-boot.png") as image:
        if image.size != (800, 600) or image.format != "PNG":
            raise ValueError("Unexpected Plymouth splash format or dimensions")
        image.verify()


if __name__ == "__main__":
    verify_theme(Path("/usr/share/plymouth/themes/simpleoffice-forky"))

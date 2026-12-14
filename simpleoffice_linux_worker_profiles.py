"""Fixed Linux RemoteApps profiles without a Flask or database dependency."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from types import MappingProxyType


def linux_preset_host() -> bool:
    # Browser/PWA/APK clients may administer a Linux server, but an embedded
    # Android Python server is not itself the Linux App Worker host.
    return sys.platform.startswith("linux") and not hasattr(sys, "getandroidapilevel")


@dataclass(frozen=True, slots=True)
class LinuxRemotePreset:
    profile_id: str
    label: str
    binaries: tuple[str, ...]
    width: int
    height: int
    private_session_bus: bool = False
    workspace_only: bool = False


_PRESET_ROWS = (
    LinuxRemotePreset("libreoffice", "LibreOffice", ("libreoffice", "soffice"), 1280, 800),
    LinuxRemotePreset("nautilus", "Nautilus", ("nautilus",), 1024, 720, True, True),
    LinuxRemotePreset("gimp", "GIMP", ("gimp",), 1280, 900),
    LinuxRemotePreset("gedit", "Gedit", ("gedit",), 1024, 720, True),
    LinuxRemotePreset("evince", "Evince", ("evince",), 1024, 800, True),
    LinuxRemotePreset("inkscape", "Inkscape", ("inkscape",), 1280, 900),
)
LINUX_REMOTE_PRESETS = MappingProxyType({preset.profile_id: preset for preset in _PRESET_ROWS})

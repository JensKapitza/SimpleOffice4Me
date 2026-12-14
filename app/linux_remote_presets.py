"""Fixed Linux RemoteApps profiles and administrator's desired state.

This store does not check the web process PATH, launch programs, contact a
worker or publish app access to other accounts.
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock

_MAX_STATE_BYTES = 4096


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


class LinuxRemotePresetStateError(ValueError):
    """The stored desired state cannot be safely read or changed."""


class LinuxRemotePresets:
    def __init__(self, root: str | Path):
        control = Path(root).expanduser().resolve() / ".simpleoffice-meta"
        self.path = control / "linux-remote-presets.json"
        self.lock = control / ".linux-remote-presets.lock"

    def enabled(self) -> set[str]:
        try:
            with self.path.open("rb") as stream:
                raw = stream.read(_MAX_STATE_BYTES + 1)
        except FileNotFoundError:
            return set()
        except OSError as exc:
            raise LinuxRemotePresetStateError from exc
        try:
            if len(raw) > _MAX_STATE_BYTES:
                raise ValueError("Oversized preset state")
            payload = json.loads(raw)
        except (ValueError, RecursionError) as exc:
            raise LinuxRemotePresetStateError from exc
        if (not isinstance(payload, dict) or set(payload) != {"version", "enabled"}
                or type(payload["version"]) is not int or payload["version"] != 1
                or not isinstance(payload["enabled"], list)):
            raise LinuxRemotePresetStateError
        ids = payload["enabled"]
        if any(not isinstance(value, str) or value not in LINUX_REMOTE_PRESETS for value in ids):
            raise LinuxRemotePresetStateError
        result = set(ids)
        if len(result) != len(ids):
            raise LinuxRemotePresetStateError
        return result

    def change(self, profile_id: str, *, enabled: bool) -> bool:
        if profile_id not in LINUX_REMOTE_PRESETS or type(enabled) is not bool:
            raise ValueError("Unknown preset or mode")
        with exclusive_file_lock(self.lock):
            ids = self.enabled()
            if (profile_id in ids) == enabled:
                return False
            if enabled:
                ids.add(profile_id)
            else:
                ids.remove(profile_id)
            atomic_json_write(self.path, {"version": 1, "enabled": sorted(ids)})
            return True

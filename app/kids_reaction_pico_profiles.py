"""Private, bounded button profiles for explicitly enrolled local Pico arrays."""
import json
import re
from pathlib import Path
from unicodedata import category

from .document_store import CONTROL_DIR, atomic_json_write
from .file_lock import exclusive_file_lock
from .kids_reaction_pico_workflow_arm import RULE_ID
from .safe_paths import resolve_under

STATION_ID = re.compile(r"[a-f0-9]{16}")
PAGE_ACTIONS = {
    "reaction": ("kids_reaction.index", "Solo reaction game", "Einzel-Reaktionsspiel"),
    "logic": ("kids_learning.logic_workshop", "Logic workshop", "Logikwerkstatt"),
    "datalogger": ("datalogger.index", "Data logger", "Datenlogger"),
}
TASK_PREFIX = "task:"
MAX_PROFILES = 20
MAX_PROFILE_FILE = 32_768


def valid_action(action):
    return isinstance(action, str) and (
        action in PAGE_ACTIONS or action.startswith(TASK_PREFIX) and bool(RULE_ID.fullmatch(action[5:]))
    )


def validate_profile(raw):
    if type(raw) is not dict or set(raw) != {"name", "bindings"}:
        raise ValueError("profile fields")
    name, bindings = raw["name"], raw["bindings"]
    if type(name) is not str or len(name) > 48 or any(category(char).startswith("C") for char in name):
        raise ValueError("profile name")
    if type(bindings) is not dict or len(bindings) > 7:
        raise ValueError("profile buttons")
    if any(type(button) is not str or len(button) != 1 or button not in "1234567" or not valid_action(action)
           for button, action in bindings.items()):
        raise ValueError("unknown button or action")
    return {"name": name.strip(), "bindings": dict(bindings)}


def _location(root, owner):
    if type(owner) is not int or owner < 1:
        raise ValueError("profile account")
    base = Path(root).resolve()
    relative = f"{CONTROL_DIR}/pico-array-profiles/{owner}.json"
    path = resolve_under(base, relative)
    if path != base / relative:
        raise ValueError("profile symbolic path")
    return path


def _read(path):
    try:
        with path.open(encoding="utf-8") as source:
            payload = source.read(MAX_PROFILE_FILE + 1)
    except FileNotFoundError:
        return {}
    if len(payload) > MAX_PROFILE_FILE:
        raise ValueError("profile store size")
    profiles = json.loads(payload)
    if type(profiles) is not dict or len(profiles) > MAX_PROFILES:
        raise ValueError("profile store")
    return profiles


def load_profile(root, owner, identity):
    if not STATION_ID.fullmatch(identity):
        raise ValueError("station id")
    if not Path(root).is_dir():
        return {"name": "", "bindings": {}}
    raw = _read(_location(root, owner)).get(identity)
    return validate_profile(raw) if raw is not None else {"name": "", "bindings": {}}


def save_profile(root, owner, identity, raw):
    if not STATION_ID.fullmatch(identity):
        raise ValueError("station id")
    profile = validate_profile(raw)
    Path(root).mkdir(parents=True, exist_ok=True)
    path = _location(root, owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(".lock")
    if lock_path.is_symlink():
        raise ValueError("profile symbolic lock")
    with exclusive_file_lock(lock_path):
        profiles = _read(path)
        if not profile["name"] and not profile["bindings"]:
            if identity in profiles:
                del profiles[identity]
                atomic_json_write(path, profiles)
            return profile
        if identity not in profiles and len(profiles) >= MAX_PROFILES:
            raise ValueError("profile limit")
        profiles[identity] = profile
        atomic_json_write(path, profiles)
    return profile

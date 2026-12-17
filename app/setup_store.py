"""Small, auditable state store for the appliance-style setup assistant."""

from __future__ import annotations

import json
from pathlib import Path

from flask import current_app, g

from .document_store import CONTROL_DIR, atomic_json_write, utc_now
from .file_lock import exclusive_file_lock
from .revision_history import RevisionHistory


USAGE_MODES = frozenset({"solo", "solo_projects", "team"})


def _account_setup_status():
    user = getattr(g, "user", None)
    if user is None:
        return {}
    if not hasattr(g, "simpleoffice_setup_status"):
        g.simpleoffice_setup_status = SetupStore(current_app.config["DOCUMENT_ROOT"]).status(str(user["username"]))
    return g.simpleoffice_setup_status


def account_usage_mode():
    return _account_setup_status().get("usage_mode", "")


def dashboard_may_provision_personnel():
    status = _account_setup_status()
    mode = status.get("usage_mode")
    return mode == "team" or (not mode and status.get("completed") is True)


class SetupStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.path = self.root / CONTROL_DIR / "setup.json"
        self.lock = self.root / CONTROL_DIR / ".setup-write.lock"
        self.history = RevisionHistory(self.root)

    def status(self, username: str) -> dict:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            value = {"version": 1, "users": {}}
        users = value.get("users", {}) if isinstance(value, dict) else {}
        item = users.get(username, {}) if isinstance(users, dict) else {}
        item = item if isinstance(item, dict) else {}
        usage = item.get("usage_mode")
        return {
            "completed": item.get("completed") is True,
            "platform": item.get("platform") if item.get("platform") in {"windows", "linux", "macos"} else "windows",
            "completed_at": str(item.get("completed_at", "")),
            "optional_skipped": item.get("optional_skipped") is True,
            "usage_mode": usage if isinstance(usage, str) and usage in USAGE_MODES else "",
        }

    def complete(self, username: str, platform: str, actor: str) -> dict:
        if username != actor:
            raise ValueError("Der Einrichtungsstatus darf nur für das eigene Konto geändert werden.")
        if platform not in {"windows", "linux", "macos"}:
            raise ValueError("Unbekanntes Betriebssystem.")
        now = utc_now()
        with exclusive_file_lock(self.lock):
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                value = {"version": 1, "users": {}}
            users = value.setdefault("users", {})
            item = users.setdefault(username, {})
            item.update(completed=True, platform=platform, completed_at=now)
            atomic_json_write(self.path, value)
        safe = {"username": username, "completed": True, "platform": platform, "completed_at": now}
        self.history.record("first_run_setup_completed", actor, "setup", username, safe)
        return safe


    def set_optional_skipped(self, username: str, skipped: bool, actor: str) -> None:
        if username != actor:
            raise ValueError("Optional setup preference belongs to the active account")
        with exclusive_file_lock(self.lock):
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                value = {"version": 1, "users": {}}
            value.setdefault("users", {}).setdefault(username, {})["optional_skipped"] = bool(skipped)
            atomic_json_write(self.path, value)

    def set_usage_mode(self, username: str, mode: str, actor: str) -> None:
        if username != actor or mode not in USAGE_MODES:
            raise ValueError("Invalid account usage mode")
        with exclusive_file_lock(self.lock):
            try:
                value = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                value = {"version": 1, "users": {}}
            value.setdefault("users", {}).setdefault(username, {})["usage_mode"] = mode
            atomic_json_write(self.path, value)

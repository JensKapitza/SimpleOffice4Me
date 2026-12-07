"""Local replication rules and optional restic snapshots.

Replication intentionally creates readable copies. Restic remains a separate,
encrypted snapshot layer; repository passwords are accepted only for one run and
are never persisted in SimpleOffice metadata.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

import click
from flask import current_app
from flask.cli import with_appcontext

from .db import get_db
from .document_copy_events import capture_copy_job_completed, copy_run_id
from .document_store import CONTROL_DIR, DocumentStore, atomic_json_write, utc_now
from .file_lock import exclusive_file_lock
from .revision_history import RevisionHistory
from .safe_paths import normalize_path, resolve_directory_under, resolve_file_under
from .v2.materialize import materialize_verified_object


CATEGORIES = ("documents", "images", "media", "notes", "contacts", "calendar", "forms", "projects", "settings")
CONTROL_FILES = {
    "notes": ("notes.json",),
    "contacts": ("contacts.json",),
    "calendar": ("calendar.json", "calendar-booking.json"),
    "forms": ("form-definitions.json", "form-records.json"),
    "projects": ("projects.json", "project-tracker.json"),
    "settings": ("settings.json",),
}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".tif", ".tiff", ".bmp"}
MEDIA_SUFFIXES = IMAGE_SUFFIXES | {".mp3", ".wav", ".ogg", ".mp4", ".mkv", ".mov", ".avi", ".webm"}


class ReplicationStore:
    def __init__(self, root: str | Path):
        self.root = normalize_path(root, strict=True)
        self.control = self.root / CONTROL_DIR
        self.path = self.control / "replication.json"
        self.history = RevisionHistory(self.root)

    def status(self) -> dict[str, Any]:
        self._initialize()
        return self._read()

    def add_target(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        path = Path(str(values.get("path", "")).strip()).expanduser()
        label = str(values.get("label", "")).strip()
        if not label or not path.is_dir():
            raise ValueError("Zielname und vorhandener Zielordner sind erforderlich")
        path = path.resolve()
        if path == self.root or self.root in path.parents or path in self.root.parents:
            raise ValueError("Hauptdatenverzeichnis und Unterordner dürfen kein Spiegelungsziel sein")
        initial_import = DocumentStore(self.root).import_directory(path, label, actor) if any(path.iterdir()) else {"copied": 0, "unchanged": 0, "skipped": 0}
        data = self.status()
        target = {
            "target_id": str(uuid.uuid4()), "label": label, "path": str(path), "created_at": utc_now(),
            "created_by": actor, "enabled": True, "last_run": None, "last_error": "",
            "initial_import": initial_import, "last_import": initial_import,
        }
        data["targets"].append(target)
        self._save(data, actor, "replication_target_created", target["target_id"])
        return target

    def set_target_enabled(self, target_id: str, enabled: bool, actor: str) -> dict[str, Any]:
        data = self.status()
        target = next((item for item in data["targets"] if item["target_id"] == target_id), None)
        if target is None:
            raise ValueError("Unbekanntes Spiegelungsziel")
        target["enabled"] = enabled
        target["paused_at"] = utc_now() if not enabled else None
        target["paused_by"] = actor if not enabled else None
        self._save(data, actor, "replication_target_resumed" if enabled else "replication_target_paused", target_id)
        return target

    def import_target(self, target_id: str, actor: str) -> dict[str, Any]:
        data = self.status()
        target = next((item for item in data["targets"] if item["target_id"] == target_id), None)
        if target is None:
            raise ValueError("Unbekanntes Spiegelungsziel")
        if target.get("enabled", True) is False:
            raise ValueError("Spiegelungsziel ist pausiert")
        path = Path(target["path"])
        if not path.is_dir():
            raise ValueError("Spiegelungsziel ist nicht verbunden")
        result = DocumentStore(self.root).import_directory(path, target["label"], actor)
        target["last_import"] = {**result, "at": utc_now()}
        self._save(data, actor, "replication_target_imported", target_id)
        return result

    def add_rule(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        data = self.status()
        target_id = str(values.get("target_id", ""))
        if not any(item["target_id"] == target_id for item in data["targets"]):
            raise ValueError("Unbekanntes Spiegelungsziel")
        categories = self._categories(values.get("categories", []))
        label = str(values.get("label", "")).strip()
        if not label or not categories:
            raise ValueError("Name und mindestens eine Datenklasse sind erforderlich")
        rule = {
            "rule_id": str(uuid.uuid4()), "label": label, "target_id": target_id,
            "categories": categories, "tags": self._tags(values.get("tags", "")),
            "enabled": True, "last_run": None, "last_result": {},
        }
        data["rules"].append(rule)
        self._save(data, actor, "replication_rule_created", rule["rule_id"])
        return rule

    def run_rule(self, rule_id: str, actor: str, *, record_completion: bool = True) -> dict[str, Any]:
        data = self.status()
        rule = next((item for item in data["rules"] if item["rule_id"] == rule_id), None)
        if not rule:
            raise ValueError("Unbekannte Spiegelungsregel")
        target = next(item for item in data["targets"] if item["target_id"] == rule["target_id"])
        target_path = Path(target["path"])
        if target.get("enabled", True) is False:
            raise ValueError("Spiegelungsziel ist pausiert")
        if not target_path.is_dir():
            raise ValueError("Spiegelungsziel ist nicht verbunden")
        copied = unchanged = 0
        manifest: dict[str, Any] = {"schema": 1, "created_at": utc_now(), "rule_id": rule_id, "files": []}
        with closing(self._sources(rule, actor)) as sources:
            for source, relative, category, document_id in sources:
                destination = target_path / "SimpleOffice-Spiegelung" / relative
                digest = self._hash(source)
                entry = {"path": str(relative), "category": category, "sha256": digest, "document_id": document_id}
                if destination.is_file() and self._hash(destination) == digest:
                    unchanged += 1
                else:
                    self._copy_verified(source, destination, digest)
                    copied += 1
                manifest["files"].append(entry)
        manifest_path = target_path / "SimpleOffice-Spiegelung" / "manifests" / f"{rule_id}.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json_write(manifest_path, manifest)
        result = {"at": utc_now(), "copied": copied, "unchanged": unchanged, "files": len(manifest["files"]), "manifest": str(manifest_path)}
        rule["last_run"] = result["at"]
        rule["last_result"] = result
        target["last_run"] = result["at"]
        target["last_error"] = ""
        self._save(data, actor, "replication_completed", rule_id)
        if record_completion:
            capture_copy_job_completed(
                self.root, actor, copy_run_id(""), files_copied=copied, rules_completed=1, rule_id=rule_id,
            )
        return result

    def run_all(
        self, actor: str, *, run_id: str = "", on_completion: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        run_id = copy_run_id(run_id)
        results, errors = [], []
        for rule in self.status()["rules"]:
            if not rule.get("enabled", True):
                continue
            try:
                results.append({"rule_id": rule["rule_id"], **self.run_rule(rule["rule_id"], actor, record_completion=False)})
            except ValueError as exc:
                errors.append({"rule_id": rule["rule_id"], "error": str(exc)})
        if not errors:
            event_id = capture_copy_job_completed(
                self.root, actor, run_id, files_copied=sum(item["copied"] for item in results),
                rules_completed=len(results),
            )
            if event_id and on_completion is not None:
                on_completion(event_id)
        return {"completed": results, "errors": errors}

    def add_restic_repository(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        label = str(values.get("label", "")).strip()
        repository = str(values.get("repository", "")).strip()
        if not label or not repository:
            raise ValueError("Name und restic-Repository sind erforderlich")
        data = self.status()
        item = {
            "repository_id": str(uuid.uuid4()), "label": label, "repository": repository,
            "categories": self._categories(values.get("categories", [])) or list(CATEGORIES),
            "tags": self._tags(values.get("tags", "")), "last_run": None, "last_error": "",
        }
        data["restic"].append(item)
        self._save(data, actor, "restic_repository_created", item["repository_id"])
        return item

    def _restore_root(self) -> Path:
        configured = os.environ.get("SIMPLEOFFICE_RESTORE_ROOT", "").strip()
        root = normalize_path(configured or (self.root / "restored"))
        root.mkdir(parents=True, exist_ok=True)
        return normalize_path(root, strict=True)

    def run_restic(self, repository_id: str, action: str, password: str, actor: str, restore_path: str = "") -> dict[str, Any]:
        data = self.status()
        item = next((value for value in data["restic"] if value["repository_id"] == repository_id), None)
        if not item:
            raise ValueError("Unbekanntes restic-Repository")
        executable = shutil.which("restic")
        if not executable:
            raise ValueError("restic ist nicht installiert")
        if not password:
            raise ValueError("Restic-Passwort wird für diesen Lauf benötigt und nicht gespeichert")
        env = {"PATH": os.environ.get("PATH", ""), "RESTIC_PASSWORD": password}
        command = [executable, "-r", item["repository"]]
        if action == "init":
            command += ["init"]
        elif action == "check":
            command += ["check"]
        elif action == "snapshots":
            command += ["snapshots", "--json"]
        elif action == "backup":
            source_root = self._restic_staging(item, actor)
            command += ["backup", "--tag", "simpleoffice", *sum((["--tag", tag] for tag in item["tags"]), []), str(source_root)]
        elif action == "restore":
            try:
                destination = resolve_directory_under(self._restore_root(), restore_path.strip() or ".")
            except (OSError, ValueError) as exc:
                raise ValueError("Wiederherstellungsordner muss innerhalb SIMPLEOFFICE_RESTORE_ROOT liegen") from exc
            command += ["restore", "latest", "--target", str(destination)]
        else:
            raise ValueError("Ungültige restic-Aktion")
        try:
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=7200, check=False)
        finally:
            if action == "backup":
                shutil.rmtree(source_root)
        output = (result.stdout + "\n" + result.stderr).strip()[-12000:]
        item["last_run"] = utc_now()
        item["last_error"] = output if result.returncode else ""
        self._save(data, actor, "restic_" + action, repository_id)
        if result.returncode:
            raise ValueError(output or f"restic beendet mit {result.returncode}")
        return {"output": output, "at": item["last_run"]}

    def _sources(self, rule: dict[str, Any], actor: str):
        categories = set(rule["categories"])
        tags = set(rule.get("tags", []))
        store = DocumentStore(self.root)
        if categories & {"documents", "images", "media"}:
            for document in store.list_documents():
                name = Path(str(document.get("last_path", "")).replace("\\", "/")).name
                document_id = str(document["document_id"])
                if not name or name in {".", ".."} or document_id in {"", ".", ".."} or Path(document_id).name != document_id or "\\" in document_id:
                    raise ValueError("Ungültiger Dokumentname für Spiegelung")
                suffix = Path(name).suffix.lower()
                category = "images" if suffix in IMAGE_SUFFIXES else "media" if suffix in MEDIA_SUFFIXES else "documents"
                if category not in categories or (tags and not tags.intersection(document.get("tags", []))):
                    continue
                with materialize_verified_object(self.root, actor, document_id) as source:
                    yield source, Path("documents") / document_id / name, category, document_id
        for category in categories:
            for filename in CONTROL_FILES.get(category, ()):
                source = self.control / filename
                if source.is_file():
                    yield resolve_file_under(self.control, filename), Path("control") / filename, category, ""

    def _restic_staging(self, item: dict[str, Any], actor: str) -> Path:
        stage = self.control / "restic-staging" / item["repository_id"]
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            stage.chmod(0o700)
        rule = {"categories": item["categories"], "tags": item["tags"]}
        manifest = {"created_at": utc_now(), "files": []}
        try:
            with closing(self._sources(rule, actor)) as sources:
                for source, relative, category, document_id in sources:
                    destination = stage / relative
                    digest = self._hash(source)
                    self._copy_verified(source, destination, digest)
                    manifest["files"].append({"path": str(relative), "category": category, "document_id": document_id, "sha256": digest})
            atomic_json_write(stage / "manifest.json", manifest)
        except Exception:
            shutil.rmtree(stage)
            raise
        return stage

    def _copy_verified(self, source: Path, destination: Path, digest: str) -> None:
        """Publish a complete checked copy without truncating an existing target."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".simpleoffice-replication-", dir=destination.parent) as temp:
            pending = Path(temp) / "content"
            shutil.copyfile(source, pending)
            if self._hash(pending) != digest:
                raise ValueError("Spiegelungskopie ist nicht identisch")
            pending.replace(destination)

    @staticmethod
    def _hash(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()

    @staticmethod
    def _tags(value: Any) -> list[str]:
        return [item.strip() for item in (value.split(",") if isinstance(value, str) else value or []) if item.strip()]

    @staticmethod
    def _categories(value: Any) -> list[str]:
        return [item for item in value if item in CATEGORIES]

    def _initialize(self) -> None:
        self.control.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            atomic_json_write(self.path, {"targets": [], "rules": [], "restic": []})

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {"targets": [], "rules": [], "restic": []}
        except (OSError, json.JSONDecodeError):
            return {"targets": [], "rules": [], "restic": []}

    def _save(self, data: dict[str, Any], actor: str, action: str, object_id: str) -> None:
        with exclusive_file_lock(self.control / ".replication-write.lock"):
            atomic_json_write(self.path, data)
            self.history.record(action, actor, "replication", object_id, data)


def _active_local_notice_account(username: str) -> str | None:
    row = get_db().execute(
        "SELECT username FROM user WHERE username=? COLLATE BINARY AND COALESCE(is_disabled, 0)=0",
        (username,),
    ).fetchone()
    return row["username"] if row else None


@click.command("run-replications")
@click.option("--actor", default="system", show_default=True)
@click.option("--run-id", default="", help="Stable opaque run ID; reuse it only for retries.")
@click.option("--notify-account", default="", help="Exact local account for opted-in batch completion notices.")
@with_appcontext
def run_replications_command(actor: str, run_id: str, notify_account: str) -> None:
    from .v3_copy_notices import dispatch_replication_notice

    root = current_app.config["DOCUMENT_ROOT"]
    try:
        recipient = _active_local_notice_account(notify_account) if notify_account else None
    except sqlite3.Error as exc:
        raise click.ClickException("notification account could not be checked") from exc
    if notify_account and not recipient:
        raise click.ClickException("notification recipient must be an active local account")

    def notify(event_id: str) -> None:
        try:
            if recipient and _active_local_notice_account(recipient):
                dispatch_replication_notice(root, event_id, actor, recipient)
        except sqlite3.Error as exc:
            current_app.logger.warning("replication notification account could not be checked: %s", type(exc).__name__)

    try:
        result = ReplicationStore(root).run_all(actor, run_id=run_id, on_completion=notify if recipient else None)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(result, ensure_ascii=False))
    if result["errors"]:
        raise click.ClickException("one or more replications failed")


def init_app(app) -> None:
    app.cli.add_command(run_replications_command)
    from . import (
        admin_lists_admin,
        clamav_scanner_admin,
        finance_admin,
        project_repo_admin,
        v3_capabilities_admin,
        federation_admin,
        federation_audio_http,
        federation_blocks_http,
        federation_blocks_v2_http,
        federation_catalog_http,
        federation_contacts_http,
        federation_discovery_http,
        federation_discovery_runtime,
        federation_connection_invite_admin,
        admin_federation_discovery,
        federation_status,
        federation_moderation_admin,
        federation_moderation_http,
        federation_http,
        federation_mail_http,
        mail_case_federation_runtime,
        resource_commander_admin,
        federation_network_admin,
        federation_peer_admin,
        federation_phase2,
        federation_print_http,
        federation_software_http,
        fritzbox_contacts,
        fritzbox_certificate_routes,
        gamification_federation_http,
        gamification_leaderboard_routes,
        license_routes,
        mail_index_routes,
        personnel_time_insights,
        printershare,
        printershare_quickwins,
        rentals,
        software_admin,
    )
    app.register_blueprint(federation_http.bp)
    app.register_blueprint(federation_discovery_http.bp)
    app.register_blueprint(admin_federation_discovery.bp)
    app.register_blueprint(federation_moderation_admin.bp)
    app.register_blueprint(federation_moderation_http.bp)
    app.register_blueprint(resource_commander_admin.bp)
    app.register_blueprint(federation_network_admin.bp)
    app.register_blueprint(federation_peer_admin.bp)
    app.register_blueprint(federation_connection_invite_admin.bp)
    app.register_blueprint(admin_lists_admin.bp)
    app.register_blueprint(clamav_scanner_admin.bp)
    app.register_blueprint(finance_admin.bp)
    app.register_blueprint(project_repo_admin.bp)
    app.register_blueprint(v3_capabilities_admin.bp)
    app.register_blueprint(federation_status.bp)
    app.register_blueprint(gamification_federation_http.bp)
    app.register_blueprint(gamification_leaderboard_routes.bp)
    app.register_blueprint(federation_catalog_http.bp)
    app.register_blueprint(federation_audio_http.bp)
    app.register_blueprint(federation_blocks_http.bp)
    app.register_blueprint(federation_blocks_v2_http.bp)
    app.register_blueprint(federation_contacts_http.bp)
    app.register_blueprint(federation_mail_http.bp)
    app.register_blueprint(federation_print_http.bp)
    app.register_blueprint(federation_software_http.bp)
    app.register_blueprint(personnel_time_insights.bp)
    app.register_blueprint(personnel_time_insights.federation_bp)
    federation_phase2.init_app(app)
    federation_discovery_runtime.init_app(app)
    mail_case_federation_runtime.init_app(app)
    app.register_blueprint(federation_admin.bp)
    app.register_blueprint(software_admin.bp)
    printershare.init_app(app)
    printershare_quickwins.init_app(app)
    app.register_blueprint(rentals.bp)
    app.register_blueprint(mail_index_routes.bp)
    app.register_blueprint(fritzbox_contacts.bp)
    app.register_blueprint(fritzbox_certificate_routes.bp)
    license_routes.init_app(app)

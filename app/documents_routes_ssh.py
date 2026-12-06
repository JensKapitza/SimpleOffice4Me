"""Document SSH source management, shared by desktop and Android."""
from __future__ import annotations

from pathlib import Path

from flask import abort, current_app, flash, g, redirect, render_template, request, url_for

from .access_control import is_admin
from .auth import login_required
from .documents_core import _store, bp
from .sftp_service import on_android


def _android_ssh_context():
    if not on_android():
        return None
    if not is_admin(g.user):
        abort(403)
    return current_app.instance_path


@bp.route("/sources/ssh")
@login_required
def ssh_sources():
    instance = _android_ssh_context()
    key = ""
    if instance and (Path(instance) / "android-sftp-client-key").is_file():
        from .android_sftp_import import public_key
        try:
            key = public_key(instance)
        except (OSError, RuntimeError, ValueError):
            flash("Der lokale SFTP-Schlüssel ist nicht verfügbar.")
    return render_template("documents/ssh_sources.html", sources=_store().ssh_sources(),
                           android_ssh=bool(instance), sftp_public_key=key)


@bp.post("/sources/ssh/client-key")
@login_required
def setup_android_sftp_key():
    instance = _android_ssh_context()
    if not instance:
        abort(404)
    from .android_sftp_import import public_key
    try:
        public_key(instance)
    except (OSError, RuntimeError, ValueError):
        flash("Der lokale SFTP-Schlüssel konnte nicht erstellt werden.")
    return redirect(url_for("documents.ssh_sources"))


@bp.post("/sources/ssh")
@login_required
def register_ssh_source():
    instance = _android_ssh_context()
    try:
        options = None
        if instance:
            from .android_sftp_import import source_options
            options = source_options(request.form.get("port", ""), request.form.get("host_fingerprint", ""))
        _store().register_ssh_source(
            request.form.get("name", ""), request.form.get("host", ""), request.form.get("username", ""),
            request.form.get("remote_path", ""), "" if instance else request.form.get("key_path", ""),
            str(g.user["username"]), sftp_options=options,
        )
        flash("SSH-Quelle registriert. Für die Synchronisation wird ein SSH-Schlüssel verwendet.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.ssh_sources"))


@bp.post("/sources/ssh/<source_id>/android-setup")
@login_required
def configure_android_ssh_source(source_id: str):
    if not _android_ssh_context():
        abort(404)
    try:
        _store().configure_android_ssh_source(source_id, request.form.get("port", ""),
                                              request.form.get("host_fingerprint", ""), str(g.user["username"]))
        flash("Android-SFTP eingerichtet. Bestehende Quelle und Importverlauf bleiben erhalten.")
    except (OSError, ValueError) as exc:
        flash(str(exc) if isinstance(exc, ValueError) else "Die SFTP-Einstellungen konnten nicht gespeichert werden.")
    return redirect(url_for("documents.ssh_sources"))


@bp.post("/sources/ssh/<source_id>/sync")
@login_required
def sync_ssh_source(source_id: str):
    instance = _android_ssh_context()
    try:
        imported = _store().sync_ssh_source(source_id, str(g.user["username"]), android_instance=instance)
        flash(f"SSH-Import abgeschlossen: {imported} Datei(en) übernommen.")
    except (OSError, RuntimeError, ValueError) as exc:
        flash(str(exc))
    return redirect(url_for("documents.ssh_sources"))


@bp.post("/sources/ssh/<source_id>/remove")
@login_required
def remove_ssh_source(source_id: str):
    _android_ssh_context()
    try:
        _store().remove_ssh_source(source_id, str(g.user["username"]))
        flash("SSH-Quelle entfernt. Auf dem entfernten System und im Archiv wurden keine Dateien gelöscht.")
    except ValueError as exc:
        flash(str(exc))
    return redirect(url_for("documents.ssh_sources"))

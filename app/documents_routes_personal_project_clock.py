"""Private project timer, independent of personnel and payroll records."""
from datetime import datetime, timezone
from time import time

from flask import abort, flash, g, make_response, redirect, render_template, request, url_for

from .access_control import has_feature
from .auth import login_required
from .db import get_db
from .documents_core import _projects, _setup, bp
from .setup_store import USAGE_MODES, account_usage_mode

_SCHEMA = """
CREATE TABLE IF NOT EXISTS personal_project_timer (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES user(id),
    project_id TEXT NOT NULL,
    started INTEGER NOT NULL,
    stopped INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS personal_project_timer_running
    ON personal_project_timer(user_id) WHERE stopped IS NULL;
CREATE INDEX IF NOT EXISTS personal_project_timer_owner
    ON personal_project_timer(user_id, id DESC);
"""


def _timer_exists(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='personal_project_timer'"
    ).fetchone() is not None


def _running(db, user_id):
    return db.execute(
        "SELECT * FROM personal_project_timer WHERE user_id=? AND stopped IS NULL", (user_id,),
    ).fetchone() if _timer_exists(db) else None


def has_running_personal_project_timer(user_id: int) -> bool:
    """Expose only whether the authenticated owner has an unfinished timer."""
    return _running(get_db(), user_id) is not None


@bp.post("/setup/usage")
@login_required
def save_usage_mode():
    mode = request.form.get("usage_mode", "")
    if mode not in USAGE_MODES or len(request.form.getlist("usage_mode")) != 1:
        abort(400)
    if mode == "solo_projects" and not has_feature(g.user, "projects"):
        abort(403)
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        if mode != "solo_projects" and _running(db, int(g.user["id"])) is not None:
            flash("Stoppe zuerst deine laufende Projektzeit." if g.language != "en" else "Stop your running project timer first.")
            return redirect(url_for("documents.personal_project_clock"), code=303)
        name = str(g.user["username"])
        _setup().set_usage_mode(name, mode, name)
    finally:
        db.rollback()  # No database rows are changed by the account preference.
    flash("Nutzung gespeichert." if g.language != "en" else "Usage saved.")
    return redirect(url_for("documents.first_run_setup") + "#usage-mode", code=303)


@bp.route("/projects/private-clock", methods=("GET", "POST"))
@login_required
def personal_project_clock():
    project_access = has_feature(g.user, "projects")
    if account_usage_mode() != "solo_projects":
        if request.method == "GET" and project_access:
            return redirect(url_for("documents.first_run_setup") + "#usage-mode", code=303)
        abort(403)
    user_id = int(g.user["id"])
    db = get_db()
    running = _running(db, user_id)
    if not project_access and (running is None or request.method == "POST" and request.form.get("action") != "stop"):
        abort(403)
    projects = {row["project_id"]: row for row in _projects().projects()} if project_access else {}
    if request.method == "POST":
        action = request.form.get("action")
        if action == "start":
            project_id = request.form.get("project_id", "")
            if project_id not in projects:
                abort(404)
            db.executescript(_SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if (_setup().status(str(g.user["username"]))["usage_mode"] != "solo_projects"
                    or not has_feature(g.user, "projects")):
                db.rollback()
                abort(403)
            started = int(time())
            db.execute(
                "INSERT INTO personal_project_timer(user_id,project_id,started) VALUES(?,?,?) ON CONFLICT DO NOTHING",
                (user_id, project_id, started),
            )
        elif action == "stop":
            raw_id = request.form.get("timer_id", "")
            if not raw_id.isascii() or not raw_id.isdecimal() or not 1 <= len(raw_id) <= 18:
                abort(400)
            if not project_access and int(raw_id) != running["id"]:
                abort(404)
            if _timer_exists(db):
                db.execute(
                    "UPDATE personal_project_timer SET stopped=max(started, ?) "
                    "WHERE id=? AND user_id=? AND stopped IS NULL", (int(time()), int(raw_id), user_id),
                )
        else:
            abort(400)
        db.commit()
        if not project_access:
            return redirect(url_for("documents.first_run_setup") + "#usage-mode", code=303)
        return redirect(url_for("documents.personal_project_clock"), code=303)

    # A project link can suggest a current choice, but never start or replace a timer.
    choices = request.args.getlist("project_id")
    requested_project = choices[0] if len(choices) == 1 and choices[0] in projects else ""
    preferred_project = requested_project if not running else ""
    other_project_running = bool(running and requested_project and running["project_id"] != requested_project)

    rows = db.execute(
        "SELECT * FROM personal_project_timer WHERE user_id=? AND stopped IS NOT NULL ORDER BY id DESC LIMIT 20",
        (user_id,),
    ).fetchall() if project_access and _timer_exists(db) else []
    fallback = "Project no longer available" if g.language == "en" else "Projekt nicht mehr verfügbar"

    def label(row):
        return projects.get(row["project_id"], {}).get("title", fallback)

    def shown(ts):
        return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    completed = [
        {"project": label(row), "start": shown(row["started"]), "seconds": row["stopped"] - row["started"]}
        for row in rows
    ]
    reply = make_response(render_template(
        "documents/personal_project_clock.html", projects=projects.values(), completed=completed,
        running=running, stopping_only=not project_access,
        preferred_project=preferred_project, other_project_running=other_project_running,
        refresh_project=requested_project if other_project_running else None,
        running_project=label(running) if running and project_access else "",
        running_start=shown(running["started"]) if running and project_access else "",
        running_elapsed=max(0, int(time()) - running["started"]) if running and project_access else None,
    ))
    reply.headers["Cache-Control"] = "private, no-store"
    reply.headers["Referrer-Policy"] = "no-referrer"
    return reply


@bp.app_context_processor
def _usage_mode_for_templates():
    return {"simpleoffice_usage_mode": account_usage_mode()}

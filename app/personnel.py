"""Contact-backed personnel planning, absence approval and punch clock."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, flash, g, has_app_context, redirect, render_template, request, url_for
from werkzeug.security import generate_password_hash

from .auth import login_required
from .contact_store import ContactStore
from .db import get_db
from .document_store import utc_now
from .settings_store import SettingsStore


bp = Blueprint("personnel", __name__, url_prefix="/personnel")
WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
PUNCH_ACTIONS = {"clock_in", "break_start", "break_end", "clock_out"}
DEFAULT_PERSONNEL_TIMEZONE = ZoneInfo("Europe/Berlin")


def _contacts() -> ContactStore:
    from flask import current_app
    return ContactStore(current_app.config["DOCUMENT_ROOT"])


def _ensure() -> None:
    db = get_db()
    db.executescript("""
    CREATE TABLE IF NOT EXISTS employee (
      id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id TEXT NOT NULL UNIQUE,
      user_id INTEGER UNIQUE, can_approve INTEGER NOT NULL DEFAULT 0,
      active INTEGER NOT NULL DEFAULT 1, schedule_json TEXT NOT NULL DEFAULT '{}',
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      FOREIGN KEY(user_id) REFERENCES user(id));
    CREATE TABLE IF NOT EXISTS employee_punch (
      id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id INTEGER NOT NULL,
      action TEXT NOT NULL, occurred_at TEXT NOT NULL, recorded_by INTEGER NOT NULL,
      FOREIGN KEY(employee_id) REFERENCES employee(id), FOREIGN KEY(recorded_by) REFERENCES user(id));
    CREATE INDEX IF NOT EXISTS employee_punch_employee_time ON employee_punch(employee_id, occurred_at);
    CREATE TABLE IF NOT EXISTS employee_absence (
      id INTEGER PRIMARY KEY AUTOINCREMENT, employee_id INTEGER NOT NULL,
      kind TEXT NOT NULL, starts_on TEXT NOT NULL, ends_on TEXT NOT NULL,
      tags_json TEXT NOT NULL DEFAULT '[]', note TEXT NOT NULL DEFAULT '',
      status TEXT NOT NULL DEFAULT 'requested', requested_at TEXT NOT NULL,
      decided_at TEXT, decided_by_employee_id INTEGER,
      FOREIGN KEY(employee_id) REFERENCES employee(id));
    CREATE TABLE IF NOT EXISTS employee_month_close (
      employee_id INTEGER NOT NULL, month TEXT NOT NULL,
      work_minutes INTEGER NOT NULL, break_minutes INTEGER NOT NULL,
      closed_at TEXT NOT NULL, PRIMARY KEY(employee_id,month),
      FOREIGN KEY(employee_id) REFERENCES employee(id));
    CREATE TABLE IF NOT EXISTS employee_flex_day (
      employee_id INTEGER NOT NULL, work_date TEXT NOT NULL,
      planned_minutes INTEGER NOT NULL, actual_minutes INTEGER NOT NULL,
      balance_minutes INTEGER NOT NULL, updated_at TEXT NOT NULL,
      PRIMARY KEY(employee_id,work_date), FOREIGN KEY(employee_id) REFERENCES employee(id));
    """)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(employee_absence)").fetchall()}
    if "deputy_employee_id" not in columns:
        # Two first requests can both see the old schema. Recheck only after
        # SQLite has granted the writer lock, also across worker processes.
        db.execute("BEGIN IMMEDIATE")
        try:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(employee_absence)").fetchall()}
            if "deputy_employee_id" not in columns:
                db.execute("ALTER TABLE employee_absence ADD COLUMN deputy_employee_id INTEGER")
            db.commit()
        finally:
            if db.in_transaction:
                db.rollback()


def _norm(value: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9äöüß]+", " ", str(value).casefold()).split())


def _username(name: str, email: str) -> str:
    base = (email.split("@", 1)[0] if "@" in email else name).casefold()
    base = re.sub(r"[^a-z0-9_.-]+", "-", base).strip("-._") or "mitarbeiter"
    candidate, number = base, 2
    while get_db().execute("SELECT 1 FROM user WHERE username=?", (candidate,)).fetchone():
        candidate, number = f"{base}-{number}", number + 1
    return candidate


def _link_or_create_user(contact: dict) -> tuple[int, str]:
    fields = contact.get("fields", {})
    email = str(fields.get("email", "")).strip().casefold()
    name = str(fields.get("display_name", "")).strip()
    db = get_db()
    matches = []
    if email:
        matches = db.execute("SELECT * FROM user WHERE lower(trim(email))=?", (email,)).fetchall()
    if not matches and name:
        matches = [row for row in db.execute("SELECT * FROM user").fetchall()
                   if _norm(row["display_name"] or row["username"]) == _norm(name)]
    if len(matches) == 1:
        return int(matches[0]["id"]), str(matches[0]["username"])
    username = _username(name, email)
    now = utc_now()
    cursor = db.execute(
        """INSERT INTO user(username,password,display_name,email,is_admin,is_disabled,
           auth_version,created_at,updated_at,profile_source)
           VALUES(?,?,?,?,0,1,1,?,?,?)""",
        (username, generate_password_hash(__import__("secrets").token_urlsafe(48)), name, email, now, now, "employee_contact"),
    )
    return int(cursor.lastrowid), username


def active_employee_profile(user_id: int, *, ensure_schema: bool = False):
    """Reuse the active-profile lookup without creating tables on a navigation page."""
    if ensure_schema:
        _ensure()
    db = get_db()
    if not ensure_schema and db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='employee'"
    ).fetchone() is None:
        return None
    return db.execute("SELECT * FROM employee WHERE user_id=? AND active=1", (user_id,)).fetchone()


def _employee_for_user(user_id: int):
    return active_employee_profile(user_id, ensure_schema=True)


def _schedule(form) -> dict:
    result = {}
    for index, day in enumerate(WEEKDAYS):
        raw = str(form.get(f"hours_{index}", "0")).replace(",", ".")
        try: hours = float(raw)
        except ValueError: raise ValueError(f"Ungültige Stunden für {day}")
        if not 0 <= hours <= 10: raise ValueError("Die tägliche Arbeitszeit muss zwischen 0 und 10 Stunden liegen")
        start = str(form.get(f"start_{index}", "08:00")).strip()
        if not re.fullmatch(r"\d{2}:\d{2}", start): raise ValueError(f"Ungültiger Beginn für {day}")
        result[str(index)] = {"hours": hours, "start": start}
    return result


def required_break_minutes(work_minutes: int) -> int:
    if work_minutes > 9 * 60: return 45
    if work_minutes >= 8 * 60: return 30
    if work_minutes > 6 * 60: return 15
    return 0


def _local_now() -> datetime:
    return datetime.now(_personnel_timezone())


def _personnel_timezone() -> ZoneInfo:
    if not has_app_context():
        return DEFAULT_PERSONNEL_TIMEZONE
    name = SettingsStore(current_app.config["DOCUMENT_ROOT"]).settings()["interface"]["timezone"]
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError):
        return DEFAULT_PERSONNEL_TIMEZONE


def _day_punches(employee_id: int, shown: date) -> list:
    local_timezone = _personnel_timezone()
    lower = datetime.combine(shown, time.min, local_timezone).astimezone(timezone.utc).isoformat(timespec="seconds")
    upper = datetime.combine(shown + timedelta(days=1), time.min, local_timezone).astimezone(timezone.utc).isoformat(timespec="seconds")
    rows = get_db().execute(
        "SELECT action,occurred_at FROM employee_punch WHERE employee_id=? AND occurred_at>=? AND occurred_at<? ORDER BY occurred_at,id",
        (employee_id, lower, upper),
    ).fetchall()
    return list(rows)


def _day_summary(employee_id: int, shown: date, now: datetime | None = None) -> dict:
    rows = _day_punches(employee_id, shown)
    active = None; break_started = None; work = breaks = 0
    for row in rows:
        stamp = datetime.fromisoformat(row["occurred_at"].replace("Z", "+00:00"))
        if row["action"] == "clock_in": active = stamp
        elif row["action"] == "break_start" and active:
            work += max(0, int((stamp - active).total_seconds() // 60)); active = None; break_started = stamp
        elif row["action"] == "break_end" and break_started:
            breaks += max(0, int((stamp - break_started).total_seconds() // 60)); break_started = None; active = stamp
        elif row["action"] == "clock_out" and active:
            work += max(0, int((stamp - active).total_seconds() // 60)); active = None
    local_current = now or _local_now()
    local_timezone = _personnel_timezone()
    if local_current.tzinfo is None: local_current = local_current.replace(tzinfo=local_timezone)
    current = local_current.astimezone(timezone.utc)
    if shown == local_current.astimezone(local_timezone).date():
        if active: work += max(0, int((current - active).total_seconds() // 60))
        if break_started: breaks += max(0, int((current - break_started).total_seconds() // 60))
    from .personnel_shift_reporting import cross_boundary_minutes
    extra_work, extra_breaks = cross_boundary_minutes(employee_id, shown, local_timezone, current)
    work += extra_work
    breaks += extra_breaks
    required = required_break_minutes(work)
    return {"work_minutes": work, "break_minutes": breaks, "required_break": required_break_minutes(work),
            "open": bool(active or break_started), "events": [dict(row) for row in rows],
            "state": rows[-1]["action"] if rows else "clock_out", "compliant": breaks >= required}


def _punch_state(employee_id: int, shown: date | None = None) -> str:
    rows = _day_punches(employee_id, shown or _local_now().date())
    return str(rows[-1]["action"]) if rows else "clock_out"


def _live_punch_state(employee_id: int, now: datetime | None = None) -> str:
    from .personnel_shift_lookup import lookup_open_shift

    now = now or _local_now()
    try:
        active = lookup_open_shift(employee_id, now)
    except ValueError:
        # The writer refuses inconsistent history instead of guessing.
        active = None
    return active[-1][0] if active else _punch_state(employee_id, now.date())


def _schedule_summary(schedule: dict, weekday: int) -> dict:
    plan = schedule.get(str(weekday), {})
    hours = float(plan.get("hours", 0) or 0)
    start = str(plan.get("start", "08:00"))
    finish = "—"
    if hours:
        begins = datetime.combine(date.today(), time.fromisoformat(start))
        finish = (begins + timedelta(minutes=round(hours * 60))).strftime("%H:%M")
    return {**plan, "hours": hours, "start": start, "end": finish}


def _absence_days(starts_on: str, ends_on: str) -> int:
    start, end = date.fromisoformat(starts_on), date.fromisoformat(ends_on)
    return sum(1 for offset in range((end - start).days + 1) if (start + timedelta(days=offset)).weekday() < 5)


def _credited_flex_minutes(actual: int, planned: int) -> int:
    """Credit at most two overtime hours per day; retain genuine undertime."""
    return min(120, actual - planned) if actual >= planned else max(-planned, actual - planned)


def _flex_account(employee_id: int, schedule: dict) -> dict:
    weekly_target = round(sum(float(value.get("hours", 0) or 0) for value in schedule.values()) * 60)
    raw = int(get_db().execute("SELECT COALESCE(SUM(balance_minutes),0) FROM employee_flex_day WHERE employee_id=?", (employee_id,)).fetchone()[0])
    balance = max(-weekly_target, min(weekly_target, raw)) if weekly_target else 0
    return {"minutes": balance, "hours": round(balance / 60, 2), "limit_hours": round(weekly_target / 60, 2), "capped": balance != raw}


def _update_flex_day(employee_id: int, shown: date, schedule: dict) -> None:
    summary = _day_summary(employee_id, shown)
    planned = round(float(schedule.get(str(shown.weekday()), {}).get("hours", 0) or 0) * 60)
    balance = _credited_flex_minutes(int(summary["work_minutes"]), planned)
    get_db().execute("""INSERT INTO employee_flex_day(employee_id,work_date,planned_minutes,actual_minutes,balance_minutes,updated_at)
        VALUES(?,?,?,?,?,?) ON CONFLICT(employee_id,work_date) DO UPDATE SET planned_minutes=excluded.planned_minutes,
        actual_minutes=excluded.actual_minutes,balance_minutes=excluded.balance_minutes,updated_at=excluded.updated_at""",
        (employee_id, shown.isoformat(), planned, summary["work_minutes"], balance, utc_now()))


def _previous_month(shown: date) -> str:
    first = shown.replace(day=1)
    return (first - timedelta(days=1)).strftime("%Y-%m")


def close_due_months(as_of: date | None = None) -> int:
    """Freeze the previous month on or after the tenth, once per employee."""
    _ensure(); shown = as_of or _local_now().date()
    if shown.day < 10: return 0
    month = _previous_month(shown); year, number = map(int, month.split("-"))
    first = date(year, number, 1)
    following = date(year + (number == 12), 1 if number == 12 else number + 1, 1)
    db = get_db()
    created = 0
    # Serialize the freeze itself with the live shift writer.
    db.execute("BEGIN IMMEDIATE")
    try:
        for employee in db.execute("SELECT id FROM employee WHERE active=1").fetchall():
            if db.execute("SELECT 1 FROM employee_month_close WHERE employee_id=? AND month=?",
                          (employee["id"], month)).fetchone():
                continue
            work = breaks = 0
            current = first
            while current < following:
                summary = _day_summary(int(employee["id"]), current)
                work += summary["work_minutes"]
                breaks += summary["break_minutes"]
                current += timedelta(days=1)
            db.execute("INSERT INTO employee_month_close(employee_id,month,work_minutes,break_minutes,closed_at) "
                       "VALUES(?,?,?,?,?)", (employee["id"], month, work, breaks, utc_now()))
            created += 1
        db.commit()
        return created
    finally:
        if db.in_transaction:
            db.rollback()


def month_is_closed(employee_id: int, month: str) -> bool:
    return get_db().execute("SELECT 1 FROM employee_month_close WHERE employee_id=? AND month=?", (employee_id, month)).fetchone() is not None


def _employee_names() -> dict[int, str]:
    rows = get_db().execute("""SELECT employee.id,user.display_name,user.username
        FROM employee LEFT JOIN user ON user.id=employee.user_id WHERE employee.active=1""").fetchall()
    return {int(row["id"]): str(row["display_name"] or row["username"] or f"Mitarbeiter {row['id']}") for row in rows}


def can_approve_personnel(user, employee) -> bool:
    return bool(user["is_admin"] or (employee and employee["can_approve"]))


def _require_hr():
    employee = _employee_for_user(int(g.user["id"]))
    if not can_approve_personnel(g.user, employee):
        abort(403)
    return employee


@bp.after_request
def _protect_focused_clock_response(response):
    if request.endpoint == "personnel.index" and request.args.get("pwa") == "clock":
        response.cache_control.private = True
        response.cache_control.no_store = True
    return response


@bp.get("")
@login_required
def index():
    if request.args.get("pwa") == "clock":
        employee = _employee_for_user(int(g.user["id"]))
        if employee is None:
            return render_template("personnel/clock.html", employee=None), 403
        from .personnel_shift_lookup import lookup_open_shift

        now = _local_now()
        zone = _personnel_timezone()
        today = now.astimezone(zone).date()
        employee_id = int(employee["id"])
        today_summary = _day_summary(employee_id, today, now)
        last_event = today_summary["events"][-1] if today_summary["events"] else None
        last_time = None
        if last_event:
            stamp = datetime.fromisoformat(last_event["occurred_at"].replace("Z", "+00:00"))
            last_time = stamp.astimezone(zone).strftime("%H:%M")
        try:
            active = lookup_open_shift(employee_id, now)
        except ValueError:
            active = None
        overnight_start = None
        prior_month_locked = False
        if active and active[0][1].astimezone(zone).date() < today:
            overnight_start = active[0][1].astimezone(zone)
            months = {stamp.astimezone(zone).strftime("%Y-%m") for _, stamp in active}
            prior_month_locked = any(
                month != today.strftime("%Y-%m") and month_is_closed(employee_id, month) for month in months
            )
        return render_template(
            "personnel/clock.html", employee={"today": today_summary},
            focused_clock=True, punch_state=active[-1][0] if active else today_summary["state"],
            last_punch_time=last_time, overnight_start=overnight_start,
            prior_shift_month_locked=prior_month_locked,
            month_locked=prior_month_locked or month_is_closed(employee_id, today.strftime("%Y-%m")),
        )
    _ensure(); close_due_months(); db = get_db(); actor_row = _employee_for_user(int(g.user["id"])); contacts = _contacts()
    dashboard_now = _local_now()
    today = dashboard_now.date()
    if actor_row is None and not g.user["is_admin"]: abort(403)
    is_hr = bool(g.user["is_admin"] or (actor_row and actor_row["can_approve"]))
    names = _employee_names()
    employees = []
    for row in db.execute("SELECT * FROM employee WHERE active=1 ORDER BY id").fetchall():
        try: contact = contacts.get(row["contact_id"], str(g.user["username"]))
        except ValueError: contact = {"contact_id": row["contact_id"], "fields": {"display_name": "Nicht sichtbarer Kontakt"}}
        schedule = json.loads(row["schedule_json"] or "{}")
        private = bool(is_hr or (actor_row and int(actor_row["id"]) == int(row["id"])))
        employee_id = int(row["id"])
        day = _day_summary(employee_id, today, now=dashboard_now)
        public_day = day if private else {"open": day["open"], "state": day["state"]}
        # Attendance is a live shift state, not the current day’s event summary.
        present = _live_punch_state(employee_id, dashboard_now) in {"clock_in", "break_start", "break_end"}
        employees.append({**dict(row), "contact": contact, "name": names.get(int(row["id"]), "—"), "schedule": schedule,
                          "week_hours": sum(float(value.get("hours", 0) or 0) for value in schedule.values()),
                          "today_plan": _schedule_summary(schedule, today.weekday()),
                          "today": public_day, "present": present, "private_time_visible": private})
        employees[-1]["flex"] = _flex_account(int(row["id"]), schedule) if private else None
    all_absences = [dict(row) for row in db.execute("SELECT * FROM employee_absence ORDER BY starts_on DESC,id DESC").fetchall()]
    all_month_closes = [dict(row) for row in db.execute("SELECT * FROM employee_month_close ORDER BY month DESC,employee_id").fetchall()]
    month_closes = all_month_closes if is_hr else [row for row in all_month_closes if actor_row and int(row["employee_id"]) == int(actor_row["id"])]
    by_id = {row["id"]: row for row in employees}
    actor = by_id.get(int(actor_row["id"])) if actor_row else None
    absences = all_absences if is_hr else [value for value in all_absences if actor and int(value["employee_id"]) == int(actor["id"])]
    for absence in absences:
        absence["employee"] = by_id.get(absence["employee_id"])
        absence["tags"] = json.loads(absence["tags_json"] or "[]")
        absence["workdays"] = _absence_days(absence["starts_on"], absence["ends_on"])
        absence["can_cancel"] = bool(actor and int(absence["employee_id"]) == int(actor["id"]) and absence["status"] == "requested")
    agenda = []
    for offset in range(14):
        shown = today + timedelta(days=offset)
        rows = []
        for item in employees:
            absence = next((value for value in all_absences if value["employee_id"] == item["id"] and value["kind"] in {"urlaub", "frei"} and value["status"] == "approved" and value["starts_on"] <= shown.isoformat() <= value["ends_on"]), None)
            rows.append({"employee": item, "plan": _schedule_summary(item["schedule"], shown.weekday()), "absence": absence})
        agenda.append({"date": shown.isoformat(), "weekday": WEEKDAYS[shown.weekday()], "rows": rows})
    available = [c for c in contacts.contacts(str(g.user["username"])) if c["contact_id"] not in {e["contact_id"] for e in employees}]
    from .staffing_hints import suggest_staffing_gaps

    return render_template("personnel/index.html", employees=employees, employee=actor, absences=absences,
                           month_closes=month_closes, agenda=agenda,
                           punch_state=_live_punch_state(int(actor["id"]), dashboard_now) if actor else "clock_out",
                           contacts=available, weekdays=WEEKDAYS, can_manage=bool(g.user["is_admin"]),
                           edit_plan_id=request.args.get("edit_plan", type=int) if g.user["is_admin"] else None,
                           can_approve=bool(actor and actor["can_approve"]),
                           staffing_hints=suggest_staffing_gaps(employees))


@bp.get("/hr")
@login_required
def hr():
    _ensure(); actor = _require_hr(); db = get_db(); names = _employee_names()
    employees = [dict(row) for row in db.execute("SELECT * FROM employee WHERE active=1 ORDER BY id").fetchall()]
    for employee in employees:
        employee["name"] = names.get(int(employee["id"]), "—")
        employee["schedule"] = json.loads(employee["schedule_json"] or "{}")
        employee["week_hours"] = sum(float(value.get("hours", 0) or 0) for value in employee["schedule"].values())
    absences = [dict(row) for row in db.execute("SELECT * FROM employee_absence ORDER BY starts_on DESC,id DESC").fetchall()]
    for absence in absences:
        absence["employee_name"] = names.get(int(absence["employee_id"]), "—")
        absence["deputy_name"] = names.get(int(absence["deputy_employee_id"]), "—") if absence.get("deputy_employee_id") else "—"
        absence["tags"] = json.loads(absence["tags_json"] or "[]")
        absence["workdays"] = _absence_days(absence["starts_on"], absence["ends_on"])
    from .staff_plan_hints import suggest_plan_gaps
    return render_template("personnel/hr.html", employees=employees, absences=absences,
                           pending=sum(item["status"] == "requested" for item in absences),
                           can_decide=bool(actor and actor["can_approve"]), actor_employee_id=int(actor["id"]) if actor else 0,
                           plan_hints=suggest_plan_gaps(employees), weekdays=WEEKDAYS,
                           can_manage=bool(g.user["is_admin"]))


@bp.get("/team-calendar")
@login_required
def team_calendar():
    _ensure(); actor = _employee_for_user(int(g.user["id"]))
    if actor is None and not g.user["is_admin"]: abort(403)
    names = _employee_names()
    rows = [dict(row) for row in get_db().execute("""SELECT * FROM employee_absence
        WHERE kind IN ('urlaub','frei') AND status='approved' ORDER BY starts_on,ends_on,id""").fetchall()]
    for row in rows:
        row["employee_name"] = names.get(int(row["employee_id"]), "—")
        row["deputy_name"] = names.get(int(row["deputy_employee_id"]), "Nicht festgelegt") if row.get("deputy_employee_id") else "Nicht festgelegt"
        row["workdays"] = _absence_days(row["starts_on"], row["ends_on"])
    from .team_absence_hints import suggest_absence_review
    return render_template("personnel/team_calendar.html", absences=rows, absence_hints=suggest_absence_review(rows))


@bp.post("/employees")
@login_required
def add_employee():
    if not g.user["is_admin"]: abort(403)
    _ensure(); contacts = _contacts(); principal = str(g.user["username"])
    contact = contacts.get(request.form.get("contact_id", ""), principal)
    owner = str(contact.get("owner", "")).strip() or ContactStore._principal(str(contact.get("created_by", "")))
    if owner != ContactStore._principal(principal):
        abort(403, description="Nur der Eigentümer kann einen Kontakt als Mitarbeiter führen")
    db = get_db(); user_id, username = _link_or_create_user(contact); now = utc_now()
    try:
        db.execute("INSERT INTO employee(contact_id,user_id,created_at,updated_at) VALUES(?,?,?,?)", (contact["contact_id"], user_id, now, now))
        contacts.share(contact["contact_id"], [*contact.get("managers", []), username], principal, readers=contact.get("readers", []))
        db.commit()
    except Exception:
        db.rollback()
        raise
    flash("Mitarbeiterkontakt verknüpft. Ein neu erzeugtes Benutzerkonto bleibt bis zur Aktivierung gesperrt.")
    return redirect(url_for("personnel.index"))


@bp.post("/employees/<int:employee_id>/settings")
@login_required
def employee_settings(employee_id: int):
    if not g.user["is_admin"]: abort(403)
    try: schedule = _schedule(request.form)
    except ValueError as exc: flash(str(exc)); return redirect(url_for("personnel.index"))
    get_db().execute("UPDATE employee SET can_approve=?,schedule_json=?,updated_at=? WHERE id=?", (int(request.form.get("can_approve") == "1"), json.dumps(schedule), utc_now(), employee_id)); get_db().commit()
    return redirect(url_for("personnel.index"))


class LivePunchRejected(ValueError):
    def __init__(self, message, *, conflict=False):
        super().__init__(message)
        self.conflict = conflict


def _store_live_punch(employee, action, actor, now, timestamp, *, audit_after=None):
    """Use one writer transaction for all ordinary clock entry points."""
    from .personnel_shift_lookup import lookup_open_shift
    from .personnel_shift_slices import confirmed_shift_minutes, plan_confirmed_shift_update

    zone = _personnel_timezone()
    today = now.astimezone(zone).date()
    employee_id = int(employee["id"])
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    try:
        if month_is_closed(employee_id, today.strftime("%Y-%m")):
            raise LivePunchRejected("Dieser Arbeitszeitmonat ist festgeschrieben", conflict=True)
        allowed = {"clock_out": {"clock_in"}, "clock_in": {"break_start", "clock_out"},
                   "break_start": {"break_end"}, "break_end": {"break_start", "clock_out"}}
        state = _punch_state(employee_id, today)
        update_dates = {today}
        summary = _day_summary(employee_id, today, now)
        work = summary["work_minutes"]
        try:
            active = lookup_open_shift(employee_id, now)
            if active and active[0][1].astimezone(zone).date() < today:
                state = active[-1][0]
                touched = {at.astimezone(zone).strftime("%Y-%m") for _, at in active}
                if any(month_is_closed(employee_id, month) for month in touched):
                    raise LivePunchRejected("Ein Monat dieser Schicht ist festgeschrieben", conflict=True)
                if state in {"clock_in", "break_end"}:
                    possible = [*active, ("clock_out", now)]
                    work = sum(totals[0] for totals in confirmed_shift_minutes(possible, zone).values())
                    if action == "clock_out":
                        update_dates.update(plan_confirmed_shift_update(
                            possible, zone, lambda month: month_is_closed(employee_id, month),
                        ))
        except LivePunchRejected:
            raise
        except ValueError as exc:
            raise LivePunchRejected("Die offene Schicht muss vor einer Buchung geprüft werden", conflict=True) from exc
        if work >= 10 * 60 and state == "clock_in" and action != "clock_out":
            raise LivePunchRejected("Nach 10 Stunden ist nur noch Gehen zulässig.")
        if action not in allowed.get(state, set()):
            raise LivePunchRejected("Diese Buchung passt nicht zum aktuellen Stempelstatus.")
        cursor = db.execute(
            "INSERT INTO employee_punch(employee_id,action,occurred_at,recorded_by) VALUES(?,?,?,?)",
            (employee_id, action, timestamp, actor),
        )
        if audit_after is not None:
            row = db.execute("SELECT * FROM employee_punch WHERE id=?", (cursor.lastrowid,)).fetchone()
            audit_after(row)
        if action == "clock_out":
            schedule = json.loads(employee["schedule_json"] or "{}")
            for shown in sorted(update_dates):
                _update_flex_day(employee_id, shown, schedule)
        db.commit()
    finally:
        if db.in_transaction:
            db.rollback()


@bp.post("/punch/<action>")
@login_required
def punch(action: str):
    if action not in PUNCH_ACTIONS: abort(404)
    target = url_for("personnel.index", pwa="clock") if request.args.get("pwa") == "clock" else url_for("personnel.index")
    employee = _employee_for_user(int(g.user["id"]))
    if employee is None: abort(403)
    try:
        _store_live_punch(employee, action, g.user["id"], _local_now(), utc_now())
    except LivePunchRejected as exc:
        if exc.conflict:
            abort(409, description=str(exc))
        flash(str(exc))
    return redirect(target)


@bp.post("/self-service")
@login_required
def self_service():
    employee = _employee_for_user(int(g.user["id"]));
    if employee is None: abort(403)
    changes = {key: request.form.get(key, "") for key in ("display_name", "email", "phone")}
    try: _contacts().patch_fields(employee["contact_id"], changes, str(g.user["username"]))
    except ValueError as exc: flash(str(exc))
    else: flash("Mitarbeiterdaten gespeichert.")
    return redirect(url_for("personnel.index"))


@bp.post("/absence")
@login_required
def request_absence():
    employee = _employee_for_user(int(g.user["id"]));
    if employee is None: abort(403)
    starts, ends = request.form.get("starts_on", ""), request.form.get("ends_on", "")
    try:
        if date.fromisoformat(ends) < date.fromisoformat(starts): raise ValueError
    except ValueError: flash("Ungültiger Zeitraum"); return redirect(url_for("personnel.index"))
    kind = request.form.get("kind", "frei")
    if kind not in {"urlaub", "frei", "krank"}: kind = "frei"
    tags = sorted({tag.strip()[:50] for tag in request.form.get("tags", "").split(",") if tag.strip()})[:20]
    status = "reported" if kind == "krank" else "requested"
    deputy_id = request.form.get("deputy_employee_id", "").strip()
    if deputy_id:
        deputy = get_db().execute("SELECT id FROM employee WHERE id=? AND active=1", (deputy_id,)).fetchone()
        if not deputy or int(deputy_id) == int(employee["id"]):
            flash("Die Vertretung muss ein anderer aktiver Mitarbeiter sein.")
            return redirect(url_for("personnel.index"))
    overlap = get_db().execute("SELECT 1 FROM employee_absence WHERE employee_id=? AND status IN ('requested','approved','reported') AND starts_on<=? AND ends_on>=?", (employee["id"], ends, starts)).fetchone()
    if overlap:
        flash("Für diesen Zeitraum besteht bereits eine Abwesenheit.")
        return redirect(url_for("personnel.index"))
    get_db().execute("INSERT INTO employee_absence(employee_id,kind,starts_on,ends_on,tags_json,note,status,requested_at,deputy_employee_id) VALUES(?,?,?,?,?,?,?,?,?)", (employee["id"], kind, starts, ends, json.dumps(tags, ensure_ascii=False), request.form.get("note", "")[:1000], status, utc_now(), int(deputy_id) if deputy_id else None)); get_db().commit()
    return redirect(url_for("personnel.index"))


@bp.post("/absence/<int:absence_id>/cancel")
@login_required
def cancel_absence(absence_id: int):
    employee = _employee_for_user(int(g.user["id"]));
    if employee is None: abort(403)
    cursor = get_db().execute("UPDATE employee_absence SET status='cancelled' WHERE id=? AND employee_id=? AND status='requested'", (absence_id, employee["id"]))
    get_db().commit()
    if not cursor.rowcount: abort(409, description="Nur eigene offene Anträge können storniert werden")
    flash("Abwesenheitsantrag storniert.")
    return redirect(url_for("personnel.index"))


@bp.post("/absence/<int:absence_id>/<decision>")
@login_required
def decide_absence(absence_id: int, decision: str):
    approver = _employee_for_user(int(g.user["id"])); row = get_db().execute("SELECT * FROM employee_absence WHERE id=?", (absence_id,)).fetchone()
    if not approver or not approver["can_approve"] or not row: abort(403)
    if int(row["employee_id"]) == int(approver["id"]): abort(403)
    if decision not in {"approved", "rejected"}: abort(404)
    get_db().execute("UPDATE employee_absence SET status=?,decided_at=?,decided_by_employee_id=? WHERE id=? AND status='requested'", (decision, utc_now(), approver["id"], absence_id)); get_db().commit()
    return redirect(url_for("personnel.hr" if request.form.get("return_to") == "hr" else "personnel.index"))

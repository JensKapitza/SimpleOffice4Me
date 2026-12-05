"""Persistent, permission-aware time-series storage for the data logger."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .sqlite_utils import connect as sqlite_connect


KINDS = {"manual", "linux", "file", "http_json", "lm_sensors"}
DEFAULT_POLL_INTERVAL_SECONDS = 5
MIN_POLL_INTERVAL_SECONDS = 1
MAX_POLL_INTERVAL_SECONDS = 60
_LOGGER = logging.getLogger(__name__)
_LEGACY_POLL_WARNING_LOCK = threading.Lock()
_LEGACY_POLL_WARNING_EMITTED = False


def pico_availability_path(config):
    path = config.get("json_path", "") if isinstance(config, dict) else ""
    return isinstance(path, str) and bool(re.fullmatch(r"nodes\.[a-z0-9_]{1,24}\.available", path))


def tracks_pico_availability(config):
    return isinstance(config, dict) and config.get("track_availability") is True and pico_availability_path(config)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _android_capture_time(raw, saved_at):
    if not isinstance(raw, str) or not re.fullmatch(r"[1-9][0-9]{12}", raw):
        raise ValueError("Invalid Android observation timestamp")
    seconds, milliseconds = divmod(int(raw), 1000)
    capture = datetime.fromtimestamp(seconds, timezone.utc) + timedelta(milliseconds=milliseconds)
    if not saved_at - timedelta(hours=1) <= capture <= saved_at + timedelta(seconds=5):
        raise ValueError("Android observation timestamp outside the local capture window")
    return capture.isoformat(timespec="milliseconds")


MOTION_OBSERVATIONS = {
    # Label, channel unit, inclusive lower/upper acceptance bounds.
    "acceleration": ("Beschleunigung mit Schwerkraft", "m/s²", 0, 2000),
    "angular_speed": ("Drehgeschwindigkeit", "rad/s", 0, 100),
    "linear_acceleration": ("Beschleunigung ohne Schwerkraft", "m/s²", 0, 2000),
    "gravity": ("Schwerkraft", "m/s²", 0, 200),
    "magnetic_field": ("Magnetfeldstärke", "µT", 0, 100000),
    "light": ("Umgebungslicht", "lx", 0, 1000000),
    "pressure": ("Luftdruck", "hPa", 0, 2000),
    "proximity": ("Näherung", "cm", 0, 1000),
    "ambient_temperature": ("Umgebungstemperatur", "°C", -100, 150),
    "humidity": ("Relative Luftfeuchte", "%", 0, 100),
}


def pico_example_namespace(actor, gateway_url):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"simpleoffice:datalogger:pico:v1:{actor}:{gateway_url}")


class DataLoggerStore:
    def __init__(self, document_root: str | Path):
        self.root = Path(document_root).resolve()
        self.meta = self.root / ".simpleoffice-meta"
        self.meta.mkdir(parents=True, exist_ok=True)
        self.path = self.meta / "datalogger.sqlite3"
        self._initialize()

    def connect(self) -> sqlite3.Connection:
        db = sqlite_connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _initialize(self) -> None:
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS metric_channel (
                  channel_id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
                  unit TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '#0d6efd', owner TEXT NOT NULL,
                  readers TEXT NOT NULL DEFAULT '[]', editors TEXT NOT NULL DEFAULT '[]',
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS metric_source (
                  source_id TEXT PRIMARY KEY, channel_id TEXT NOT NULL REFERENCES metric_channel(channel_id) ON DELETE CASCADE,
                  name TEXT NOT NULL, kind TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}', interval_seconds INTEGER NOT NULL,
                  enabled INTEGER NOT NULL DEFAULT 1, next_run_at TEXT, last_run_at TEXT, last_status TEXT, last_error_code TEXT,
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                  poll_generation INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS source_due ON metric_source(enabled, next_run_at);
                CREATE TABLE IF NOT EXISTS metric_sample (
                  sample_id INTEGER PRIMARY KEY AUTOINCREMENT, channel_id TEXT NOT NULL REFERENCES metric_channel(channel_id) ON DELETE CASCADE,
                  source_id TEXT REFERENCES metric_source(source_id) ON DELETE SET NULL, measured_at TEXT NOT NULL,
                  value REAL NOT NULL, quality TEXT NOT NULL DEFAULT 'good', metadata TEXT NOT NULL DEFAULT '{}',
                  UNIQUE(channel_id, source_id, measured_at)
                );
                CREATE INDEX IF NOT EXISTS sample_channel_time ON metric_sample(channel_id, measured_at DESC);
                CREATE INDEX IF NOT EXISTS sample_source_latest ON metric_sample(channel_id, source_id, sample_id DESC);
                CREATE TABLE IF NOT EXISTS metric_event (
                  event_id INTEGER PRIMARY KEY AUTOINCREMENT, occurred_at TEXT NOT NULL, actor TEXT NOT NULL,
                  action TEXT NOT NULL, target_type TEXT NOT NULL, target_id TEXT NOT NULL,
                  outcome TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS event_target ON metric_event(target_type, target_id, occurred_at DESC);
                CREATE INDEX IF NOT EXISTS event_pico_state ON metric_event(target_id, event_id DESC)
                  WHERE target_type='channel' AND action IN ('pico_available', 'pico_unavailable');
                -- Keep these database bounds aligned with the constants above.
                CREATE TABLE IF NOT EXISTS metric_setting (
                  setting_id INTEGER PRIMARY KEY CHECK(setting_id=1),
                  poll_interval_seconds INTEGER NOT NULL CHECK(poll_interval_seconds BETWEEN 1 AND 60),
                  updated_at TEXT NOT NULL, updated_by TEXT NOT NULL
                );
            """)
            if not self._has_poll_generation(db):
                db.execute("BEGIN IMMEDIATE")
                if not self._has_poll_generation(db):
                    db.execute("ALTER TABLE metric_source ADD COLUMN poll_generation INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _has_poll_generation(db):
        return any(row["name"] == "poll_generation" for row in db.execute("PRAGMA table_info(metric_source)"))

    @staticmethod
    def _validate_poll_interval(value) -> int:
        if type(value) not in (int, str):
            raise ValueError("Das Pollintervall muss eine ganze Zahl sein.")
        try:
            seconds = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Das Pollintervall muss eine ganze Zahl sein.") from exc
        if not MIN_POLL_INTERVAL_SECONDS <= seconds <= MAX_POLL_INTERVAL_SECONDS:
            raise ValueError("Das Pollintervall muss zwischen 1 und 60 Sekunden liegen.")
        return seconds

    @staticmethod
    def _legacy_poll_interval() -> int:
        global _LEGACY_POLL_WARNING_EMITTED
        try:
            seconds = int(os.environ.get(
                "SIMPLEOFFICE_DATALOGGER_TICK_SECONDS", str(DEFAULT_POLL_INTERVAL_SECONDS),
            ))
        except (TypeError, ValueError, OverflowError):
            with _LEGACY_POLL_WARNING_LOCK:
                if not _LEGACY_POLL_WARNING_EMITTED:
                    _LOGGER.warning("Invalid legacy datalogger poll interval; using the default")
                    _LEGACY_POLL_WARNING_EMITTED = True
            return DEFAULT_POLL_INTERVAL_SECONDS
        return max(MIN_POLL_INTERVAL_SECONDS, min(seconds, MAX_POLL_INTERVAL_SECONDS))

    def poll_interval_seconds(self) -> int:
        """Read the saved interval or preserve the legacy worker environment fallback."""
        with self.connect() as db:
            row = db.execute(
                "SELECT poll_interval_seconds FROM metric_setting WHERE setting_id=1",
            ).fetchone()
        if row is None:
            return self._legacy_poll_interval()
        return self._validate_poll_interval(row["poll_interval_seconds"])

    def update_poll_interval(self, value, actor: str) -> int:
        seconds = self._validate_poll_interval(value)
        with self.connect() as db:
            db.execute(
                "INSERT INTO metric_setting(setting_id,poll_interval_seconds,updated_at,updated_by) "
                "VALUES(1,?,?,?) ON CONFLICT(setting_id) DO UPDATE SET "
                "poll_interval_seconds=excluded.poll_interval_seconds, "
                "updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (seconds, utc_now(), str(actor)),
            )
            self._event(
                db, str(actor), "poll_interval_updated", "setting", "datalogger",
                detail={"poll_interval_seconds": seconds},
            )
        return seconds

    @staticmethod
    def _names(value: str) -> set[str]:
        try:
            data = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return set()
        return {str(item) for item in data if isinstance(item, str)} if isinstance(data, list) else set()

    @classmethod
    def can_read(cls, channel, actor: str, admin: bool = False) -> bool:
        return admin or channel["owner"] == actor or actor in cls._names(channel["readers"]) or actor in cls._names(channel["editors"])

    @classmethod
    def can_edit(cls, channel, actor: str, admin: bool = False) -> bool:
        return admin or channel["owner"] == actor or actor in cls._names(channel["editors"])

    def _event(self, db, actor, action, target_type, target_id, outcome="success", detail=None):
        db.execute("INSERT INTO metric_event(occurred_at,actor,action,target_type,target_id,outcome,detail) VALUES(?,?,?,?,?,?,?)",
                   (utc_now(), actor, action, target_type, target_id, outcome, json.dumps(detail or {}, ensure_ascii=False, sort_keys=True)))

    def create_channel(self, name: str, owner: str, description="", unit="", color="#0d6efd", readers=(), editors=()) -> str:
        name = name.strip()[:160]
        if not name:
            raise ValueError("Ein Name ist erforderlich.")
        if not color.startswith("#") or len(color) != 7:
            color = "#0d6efd"
        channel_id, now = str(uuid.uuid4()), utc_now()
        with self.connect() as db:
            db.execute("INSERT INTO metric_channel VALUES(?,?,?,?,?,?,?,?,?,?)", (channel_id, name, description.strip()[:2000], unit.strip()[:40], color, owner, json.dumps(sorted(set(readers))), json.dumps(sorted(set(editors))), now, now))
            self._event(db, owner, "channel_created", "channel", channel_id)
        return channel_id

    def channel(self, channel_id: str):
        with self.connect() as db:
            return db.execute("SELECT * FROM metric_channel WHERE channel_id=?", (channel_id,)).fetchone()

    def channels_for(self, actor: str, admin=False):
        with self.connect() as db:
            rows = db.execute("SELECT * FROM metric_channel ORDER BY name COLLATE NOCASE").fetchall()
        return [row for row in rows if self.can_read(row, actor, admin)]

    def update_channel(self, channel_id, actor, admin=False, **values):
        channel = self.channel(channel_id)
        if not channel or not self.can_edit(channel, actor, admin):
            raise PermissionError
        readers = sorted(set(values.get("readers", self._names(channel["readers"]))))
        editors = sorted(set(values.get("editors", self._names(channel["editors"]))))
        with self.connect() as db:
            db.execute("UPDATE metric_channel SET name=?,description=?,unit=?,color=?,readers=?,editors=?,updated_at=? WHERE channel_id=?",
                       (str(values.get("name", channel["name"])).strip()[:160], str(values.get("description", channel["description"])).strip()[:2000], str(values.get("unit", channel["unit"])).strip()[:40], str(values.get("color", channel["color"]))[:7], json.dumps(readers), json.dumps(editors), utc_now(), channel_id))
            self._event(db, actor, "channel_updated", "channel", channel_id, detail={"readers": readers, "editors": editors})

    def add_source(self, channel_id, actor, kind, name, config, interval_seconds=60, admin=False):
        channel = self.channel(channel_id)
        if not channel or not self.can_edit(channel, actor, admin):
            raise PermissionError
        if kind not in KINDS or kind == "manual":
            raise ValueError("Unbekannte automatische Quelle.")
        interval = max(10, min(int(interval_seconds), 86400))
        source_id, now = str(uuid.uuid4()), utc_now()
        with self.connect() as db:
            db.execute("INSERT INTO metric_source(source_id,channel_id,name,kind,config,interval_seconds,enabled,next_run_at,created_at,updated_at) VALUES(?,?,?,?,?,?,1,?,?,?)", (source_id, channel_id, name.strip()[:160] or kind, kind, json.dumps(config, sort_keys=True), interval, now, now, now))
            self._event(db, actor, "source_created", "source", source_id, detail={"channel_id": channel_id, "kind": kind, "interval_seconds": interval})
        return source_id

    def provision_server_preset(self, actor, metric, name, unit, description, config):
        """Atomically add a private preset or open its existing channel."""
        identity = uuid.uuid5(uuid.NAMESPACE_URL, f'simpleoffice:datalogger:server:v1:{actor}:{metric}')
        channel_id, source_id = str(identity), str(uuid.uuid5(identity, 'source'))
        now = utc_now()
        with self.connect() as db:
            created = db.execute("INSERT OR IGNORE INTO metric_channel VALUES(?,?,?,?,?,?,?,?,?,?)",
                                 (channel_id, name, description, unit, '#0d6efd', actor, '[]', '[]', now, now))
            if created.rowcount:
                db.execute("""INSERT INTO metric_source(source_id,channel_id,name,kind,config,interval_seconds,enabled,next_run_at,created_at,updated_at)
                              VALUES(?,?,?,?,?,60,1,?,?,?)""",
                           (source_id, channel_id, 'Dieser Server', 'linux', json.dumps(config, sort_keys=True), now, now, now))
                self._event(db, actor, 'server_preset_created', 'channel', channel_id, detail={'metric': metric})
        return channel_id

    def provision_pico_example(self, actor, gateway_url, unit, *, availability=False):
        """Provision private channels and fixed sources together; never re-enable an existing source."""
        identity = pico_example_namespace(actor, gateway_url)
        entries = [("room_a", "A", "value"), ("room_b", "B", "value")]
        if availability:
            entries.extend((node, label, "available") for node, label, _ in tuple(entries))
        now = utc_now()
        created = 0
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for node, label, kind in entries:
                channel = uuid.uuid5(identity, f"{node}:{kind}")
                channel_id = str(channel)
                cfg = {"url": gateway_url, "json_path": f"nodes.{node}.{kind}", "timeout": 5}
                name = f"Pico-Knoten {label}"
                metric_unit = unit
                if kind == "available":
                    name = f"{name} erreichbar"
                    metric_unit = ""
                    cfg["track_availability"] = True
                name += f" · {gateway_url.removeprefix('http://').removesuffix('/status')}"
                result = db.execute(
                    """INSERT INTO metric_channel VALUES(?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(channel_id) DO NOTHING""",
                    (channel_id, name, "Voreinstellung für das Pico-Gateway.", metric_unit, "#0d6efd",
                     actor, "[]", "[]", now, now),
                )
                if not result.rowcount:
                    continue
                source_id = str(uuid.uuid5(channel, "source"))
                db.execute(
                    """INSERT INTO metric_source(source_id,channel_id,name,kind,config,interval_seconds,
                                                 enabled,next_run_at,created_at,updated_at)
                       VALUES(?,?,?,'http_json',?,60,1,?,?,?)""",
                    (source_id, channel_id, "Pico-Gateway", json.dumps(cfg, sort_keys=True), now, now, now),
                )
                self._event(db, actor, "pico_preset_created", "channel", channel_id, detail={"metric": kind})
                created += 1
        return created

    def pico_source_observations(self, actor):
        """Read bounded wizard-created source results, not manually entered channel values."""
        with self.connect() as db:
            return db.execute(
                """SELECT c.channel_id,c.unit,c.owner,m.source_id,m.config,m.enabled,m.interval_seconds,
                          m.next_run_at,m.last_run_at,m.last_status,m.last_error_code,s.value,s.measured_at
                     FROM metric_channel c JOIN metric_source m ON m.channel_id=c.channel_id
                     LEFT JOIN metric_sample s ON s.sample_id=(
                        SELECT last.sample_id FROM metric_sample last
                         WHERE last.channel_id=c.channel_id AND last.source_id=m.source_id
                         ORDER BY last.sample_id DESC LIMIT 1)
                    WHERE c.owner=? AND m.kind='http_json' AND m.name='Pico-Gateway'
                    ORDER BY c.created_at DESC,c.channel_id LIMIT 64""",
                (actor,),
            ).fetchall()

    def sources(self, channel_id):
        with self.connect() as db:
            return db.execute("SELECT * FROM metric_source WHERE channel_id=? ORDER BY name", (channel_id,)).fetchall()

    def set_source_enabled(self, source_id, actor, enabled, admin=False):
        with self.connect() as db:
            source = db.execute("SELECT * FROM metric_source WHERE source_id=?", (source_id,)).fetchone()
        channel = self.channel(source["channel_id"]) if source else None
        if not channel or not self.can_edit(channel, actor, admin):
            raise PermissionError
        with self.connect() as db:
            db.execute(
                "UPDATE metric_source SET enabled=?,next_run_at=?,updated_at=?,poll_generation=poll_generation+1 "
                "WHERE source_id=?", (int(bool(enabled)), utc_now(), utc_now(), source_id),
            )
            self._event(db, actor, "source_enabled" if enabled else "source_disabled", "source", source_id)

    def add_sample(self, channel_id, value, actor, source_id=None, measured_at=None, metadata=None, admin=False):
        channel = self.channel(channel_id)
        if not channel or (source_id is None and not self.can_edit(channel, actor, admin)):
            raise PermissionError
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Messwert muss endlich sein.")
        when = measured_at or utc_now()
        datetime.fromisoformat(when.replace("Z", "+00:00"))
        with self.connect() as db:
            self._write_sample(db, channel_id, source_id, when, number, metadata, actor)

    def add_motion_observation(self, channel_id, kind, value, actor, *, admin=False, captured_at_ms=None):
        """Record a deliberately submitted observation, not an attested device measurement."""
        if kind not in MOTION_OBSERVATIONS:
            raise ValueError("Unbekannter Android-Sensor.")
        _, unit, minimum, maximum = MOTION_OBSERVATIONS[kind]
        number = float(value)
        if not math.isfinite(number) or not minimum <= number <= maximum:
            raise ValueError("Ungültiger Messwert.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            channel = db.execute("SELECT * FROM metric_channel WHERE channel_id=?", (channel_id,)).fetchone()
            if channel is None or not self.can_edit(channel, actor, admin):
                raise PermissionError
            if channel["unit"] != unit:
                raise ValueError("Die Einheit des Kanals passt nicht zum Messwert.")
            metadata = {"observation": kind}
            if captured_at_ms is None:
                when = utc_now()
            else:
                saved_at = datetime.now(timezone.utc)
                when = _android_capture_time(captured_at_ms, saved_at)
                metadata["saved_at"] = saved_at.isoformat(timespec="milliseconds")
            self._write_sample(db, channel_id, None, when, number, metadata, actor)

    def _write_sample(self, db, channel_id, source_id, when, number, metadata, actor):
        sample = db.execute(
            "INSERT OR IGNORE INTO metric_sample(channel_id,source_id,measured_at,value,metadata) VALUES(?,?,?,?,?)",
            (channel_id, source_id, when, number, json.dumps(metadata or {}, ensure_ascii=False)),
        )
        if not sample.rowcount:
            return False
        self._event(db, actor, "sample_recorded", "channel", channel_id, detail={"source_id": source_id or "manual"})
        return True

    def _write_pico_availability(self, db, channel_id, source_id, when, value):
        """Record only actual transitions between inserted, valid observations."""
        if type(value) not in (int, float) or value not in (0, 1):
            raise ValueError("invalid numeric sensor availability")
        previous = db.execute(
            """SELECT value FROM metric_sample WHERE channel_id=? AND source_id=?
               ORDER BY sample_id DESC LIMIT 1""", (channel_id, source_id),
        ).fetchone()
        actor = "system:datalogger"
        if (self._write_sample(db, channel_id, source_id, when, value, None, actor)
                and previous and previous["value"] in (0, 1) and previous["value"] != value):
            change = "pico_available" if value == 1 else "pico_unavailable"
            self._event(db, actor, change, "channel", channel_id, detail={"source_id": source_id})

    def add_pico_availability_sample(self, channel_id, source_id, value):
        """Persist a trusted availability observation for an enabled Pico source."""
        if type(value) not in (int, float) or value not in (0, 1):
            raise ValueError("invalid numeric sensor availability")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            src = db.execute(
                "SELECT enabled, config FROM metric_source WHERE source_id=? AND channel_id=? AND kind='http_json'",
                (source_id, channel_id),
            ).fetchone()
            if not src or not src["enabled"] or not tracks_pico_availability(json.loads(src["config"])):
                return False
            self._write_pico_availability(db, channel_id, source_id, utc_now(), value)
            return True

    def pico_availability_changes(self, channel_id):
        with self.connect() as db:
            rows = db.execute(
                """SELECT occurred_at, action, detail FROM metric_event
                   WHERE target_type='channel' AND target_id=? AND action IN ('pico_available', 'pico_unavailable')
                   ORDER BY event_id DESC LIMIT 20""", (channel_id,),
            ).fetchall()
        return [{"occurred_at": row["occurred_at"], "available": row["action"] == "pico_available",
                 "source_id": json.loads(row["detail"])["source_id"]} for row in rows]

    @staticmethod
    def _sample_range_clause(start, end) -> tuple[str, tuple]:
        if start and end:
            return "channel_id=? AND measured_at>=? AND measured_at<=?", (start, end)
        if start:
            return "channel_id=? AND measured_at>=?", (start,)
        if end:
            return "channel_id=? AND measured_at<=?", (end,)
        return "channel_id=?", ()

    def sample_count(self, channel_id, start=None, end=None, *, utc_window=None):
        if utc_window:
            query = "SELECT COUNT(*) FROM metric_sample WHERE channel_id=? AND julianday(measured_at)>=julianday(?) AND julianday(measured_at)<julianday(?)"
            args = (channel_id, *utc_window)
        elif start and end:
            query = "SELECT COUNT(*) FROM metric_sample WHERE channel_id=? AND measured_at>=? AND measured_at<=?"
            args = (channel_id, start, end)
        elif start:
            query = "SELECT COUNT(*) FROM metric_sample WHERE channel_id=? AND measured_at>=?"
            args = (channel_id, start)
        elif end:
            query = "SELECT COUNT(*) FROM metric_sample WHERE channel_id=? AND measured_at<=?"
            args = (channel_id, end)
        else:
            query = "SELECT COUNT(*) FROM metric_sample WHERE channel_id=?"
            args = (channel_id,)
        with self.connect() as db:
            return int(db.execute(query, args).fetchone()[0])

    def samples(self, channel_id, limit=1000, start=None, end=None, offset=0, *, utc_window=None):
        limit = max(1, min(int(limit), 10000))
        offset = max(0, int(offset))
        base = """SELECT sample.measured_at,sample.value,sample.quality,sample.source_id,
                       sample.metadata,source.name AS source_name,source.kind AS source_kind,
                       source.config AS source_config
                  FROM metric_sample AS sample
                  LEFT JOIN metric_source AS source ON source.source_id=sample.source_id
        """
        if utc_window:
            query = base + " WHERE sample.channel_id=? AND julianday(sample.measured_at)>=julianday(?) AND julianday(sample.measured_at)<julianday(?) ORDER BY julianday(sample.measured_at) DESC, sample.rowid DESC LIMIT ? OFFSET ?"
            args = (channel_id, *utc_window, limit, offset)
        elif start and end:
            query = base + " WHERE sample.channel_id=? AND sample.measured_at>=? AND sample.measured_at<=? ORDER BY sample.measured_at DESC LIMIT ? OFFSET ?"
            args = (channel_id, start, end, limit, offset)
        elif start:
            query = base + " WHERE sample.channel_id=? AND sample.measured_at>=? ORDER BY sample.measured_at DESC LIMIT ? OFFSET ?"
            args = (channel_id, start, limit, offset)
        elif end:
            query = base + " WHERE sample.channel_id=? AND sample.measured_at<=? ORDER BY sample.measured_at DESC LIMIT ? OFFSET ?"
            args = (channel_id, end, limit, offset)
        else:
            query = base + " WHERE sample.channel_id=? ORDER BY sample.measured_at DESC LIMIT ? OFFSET ?"
            args = (channel_id, limit, offset)
        with self.connect() as db:
            rows = db.execute(query, args).fetchall()
        result = []
        for row in reversed(rows):
            item = dict(row)
            try:
                config = json.loads(item.pop("source_config") or "{}")
            except (TypeError, json.JSONDecodeError):
                config = {}
            try:
                item["metadata"] = json.loads(item.get("metadata") or "{}")
            except (TypeError, json.JSONDecodeError):
                item["metadata"] = {}
            item["source_name"] = item.get("source_name") or "Manuelle Eingabe"
            item["source_kind"] = item.get("source_kind") or "manual"
            item["source_metric"] = str(config.get("json_path") or config.get("metric") or config.get("path") or "").strip()
            observation = item["metadata"].get("observation") if isinstance(item["metadata"], dict) else None
            if (item["source_id"] is None and isinstance(observation, str)
                    and observation in MOTION_OBSERVATIONS):
                item.update(source_name="Android-Sensor (übermittelt)", source_kind="android_sensor",
                            source_metric=MOTION_OBSERVATIONS[observation][0])
                saved_at = item["metadata"].get("saved_at")
                item["time_basis"] = "device_reported" if saved_at else "received"
                if saved_at:
                    item["saved_at"] = saved_at
            result.append(item)
        return result

    def due_sources(self, limit=100):
        with self.connect() as db:
            return db.execute("SELECT * FROM metric_source WHERE enabled=1 AND (next_run_at IS NULL OR next_run_at<=?) ORDER BY next_run_at LIMIT ?", (utc_now(), limit)).fetchall()

    @staticmethod
    def _current_poll(db, scheduled):
        return db.execute(
            """SELECT * FROM metric_source WHERE source_id=? AND enabled=1
               AND poll_generation=? AND next_run_at IS ?""",
            (scheduled["source_id"], scheduled["poll_generation"], scheduled["next_run_at"]),
        ).fetchone()

    def poll_is_current(self, scheduled):
        """Check snapshots again before dispatch, without holding a lock during I/O."""
        with self.connect() as db:
            return self._current_poll(db, scheduled) is not None

    def complete_poll(self, scheduled, *, value=None, error_code=""):
        """Commit the result only for the enabled source and unchanged scheduled poll."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            source = self._current_poll(db, scheduled)
            if source is None:
                return False
            if not error_code:
                number = float(value)
                if not math.isfinite(number):
                    raise ValueError("invalid numeric observation")
                channel_id, source_id = source["channel_id"], source["source_id"]
                if source["kind"] == "http_json" and tracks_pico_availability(json.loads(source["config"])):
                    self._write_pico_availability(db, channel_id, source_id, utc_now(), number)
                else:
                    self._write_sample(db, channel_id, source_id, utc_now(), number, None, "system:datalogger")
            self._finish_poll(db, source, "error" if error_code else "ok", error_code)
            return True

    def finish_source(self, source_id, status, error_code=""):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            source = db.execute(
                "SELECT * FROM metric_source WHERE source_id=? AND enabled=1", (source_id,),
            ).fetchone()
            if source:
                self._finish_poll(db, source, status, error_code)

    def _finish_poll(self, db, source, status, error_code):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        next_run = now + timedelta(seconds=source["interval_seconds"])
        code = error_code[:80]
        db.execute(
            "UPDATE metric_source SET last_run_at=?,next_run_at=?,last_status=?,last_error_code=?,updated_at=?,"
            "poll_generation=poll_generation+1 WHERE source_id=?",
            (now.isoformat(), next_run.isoformat(), status, code, now.isoformat(), source["source_id"]),
        )
        if status == "error":
            self._event(db, "worker", "collection_error", "channel", source["channel_id"],
                        outcome="error", detail={"source_id": source["source_id"], "code": code})

    def collection_errors(self, channel_id, utc_window, *, limit=50):
        with self.connect() as db:
            rows = db.execute("""SELECT occurred_at, detail FROM metric_event
                                WHERE target_type='channel' AND target_id=? AND action='collection_error'
                                  AND occurred_at>=? AND occurred_at<?
                                ORDER BY occurred_at DESC, event_id DESC LIMIT ?""",
                              (channel_id, *utc_window, min(max(limit, 1), 10000))).fetchall()
        return [{'occurred_at': row['occurred_at'], **json.loads(row['detail'])} for row in rows]

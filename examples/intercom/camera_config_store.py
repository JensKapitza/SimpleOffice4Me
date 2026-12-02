"""Private on-station persistence for optional ONVIF setup plans."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3

from camera_plan import CameraReview, LocalCameraImport, PlannedCamera


@dataclass(frozen=True)
class SavedCameraReview:
    camera: CameraReview
    revision: int


class CameraConfigStore:
    """An operator-owned directory; neither the door nor a Web caller can write it."""

    def __init__(self, directory, station_id):
        if not isinstance(station_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", station_id):
            raise ValueError("invalid station ID")
        directory = Path(directory).absolute()
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("a local station directory is required")
        info = directory.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("station directory must belong to this user and be private")
        self._file = directory / "camera-config.sqlite3"
        self._station = station_id
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS camera ("
                "id INTEGER PRIMARY KEY CHECK(id=1), station TEXT NOT NULL, "
                "revision INTEGER NOT NULL, name TEXT, address TEXT, port INTEGER)"
            )
            conn.execute("INSERT OR IGNORE INTO camera VALUES (1, ?, 0, NULL, NULL, NULL)", (station_id,))
            self._state(conn)

    @contextmanager
    def _connect(self):
        if self._file.is_symlink():
            raise ValueError("unexpected camera configuration link")
        conn = sqlite3.connect(self._file, timeout=2)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _state(self, conn):
        station, revision, name, address, port = conn.execute(
            "SELECT station, revision, name, address, port FROM camera WHERE id=1"
        ).fetchone()
        if station != self._station:
            raise ValueError("camera configuration belongs to a different station")
        return revision, PlannedCamera(name, address, port) if revision else None

    def current(self):
        with self._connect() as conn:
            return self._state(conn)[1]

    def preview(self, contents):
        with self._connect() as conn:
            revision, current = self._state(conn)
            service = LocalCameraImport(self._station, lambda: current, None)
            return SavedCameraReview(service.preview(contents), revision)

    def confirm(self, contents, reviewed):
        """Apply only the plan and revision shown to the local operator."""
        if not isinstance(reviewed, SavedCameraReview):
            raise ValueError("camera review required")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            revision, current = self._state(conn)
            if revision != reviewed.revision:
                raise ValueError("local camera configuration changed")

            def save(camera):
                conn.execute(
                    "UPDATE camera SET revision=revision+1, name=?, address=?, port=? WHERE id=1",
                    (camera.name, camera.address, camera.port),
                )

            return LocalCameraImport(self._station, lambda: current, save).confirm(contents, reviewed.camera)

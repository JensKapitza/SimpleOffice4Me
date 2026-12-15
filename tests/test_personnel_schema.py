"""Isolated SQLite regression for concurrent personnel schema upgrades."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier, local
import unittest
from unittest.mock import patch

from app.personnel import _ensure


class PersonnelSchemaTest(unittest.TestCase):
    def test_two_first_connections_upgrade_legacy_absence_schema_once(self):
        with tempfile.TemporaryDirectory() as work:
            database = Path(work) / "personnel.sqlite"
            with sqlite3.connect(database) as setup:
                setup.execute("CREATE TABLE employee_absence(id INTEGER PRIMARY KEY)")
                setup.execute("INSERT INTO employee_absence(id) VALUES (17)")
            setup.close()
            ready, connections = Barrier(2), local()

            class SimultaneousLegacyRead(sqlite3.Connection):
                saw_legacy_schema = False

                def execute(self, sql, parameters=(), /):
                    result = super().execute(sql, parameters)
                    if sql == "PRAGMA table_info(employee_absence)" and not self.saw_legacy_schema:
                        self.saw_legacy_schema = True
                        snapshot = result.fetchall()
                        ready.wait(timeout=5)

                        class Snapshot:
                            def fetchall(self):
                                return snapshot

                        return Snapshot()
                    return result

            def initialize():
                connection = sqlite3.connect(database, timeout=5.0, factory=SimultaneousLegacyRead)
                connection.row_factory = sqlite3.Row
                connections.current = connection
                try:
                    _ensure()
                    return connection.in_transaction
                finally:
                    connection.close()

            with patch("app.personnel.get_db", side_effect=lambda: connections.current):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(initialize) for _ in range(2)]
                    self.assertEqual([False, False], [job.result(timeout=12) for job in futures])

            check = sqlite3.connect(database)
            try:
                self.assertEqual([(17, None)], check.execute(
                    "SELECT id, deputy_employee_id FROM employee_absence"
                ).fetchall())
            finally:
                check.close()

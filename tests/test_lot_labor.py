"""Use canonical task time and object stores with a temporary local database."""

from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4

from app.library.lot_labor import LotLabor
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from app.project_store import ProjectStore
from app.todo_store import TodoStore


class LotLaborTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.library = LibraryStore(tmp.name)
        self.todo = TodoStore(tmp.name)
        self.objects = ObjectStore(tmp.name)
        self.lot = self.objects.create({"name": "Palette", "type": "item"}, "owner")["object_id"]
        self.project = ProjectStore(tmp.name).create_project({"title": "Sortieren"}, "owner")["project_id"]
        self.task = self.todo.add("Sortieren", "owner", {"project_id": self.project})["id"]
        self.entry = self.todo.book_time(self.task, 60, "Not retained", "owner", "2026-11-30")
        self.ids = self.project, self.task, self.entry["entry_id"]

    def log(self):
        return LotLabor(self.library, self.todo, self.objects)

    def test_explicit_correction_keeps_original_rate_and_records_delta(self):
        log = self.log()
        review = log.review(*self.ids, actor="owner")
        result = log.confirm(self.lot, *self.ids, actor="owner", reviewed=review, hourly_cents=3000)
        self.assertNotIn("note", result["source"])
        self.assertEqual(result, log.confirm(self.lot, *self.ids, actor="owner", reviewed=review, hourly_cents=3000))
        with self.assertRaises(ValueError):
            log.confirm(self.lot, *self.ids, actor="owner", reviewed=review, hourly_cents=3600)
        self.todo.update(self.task, {"time_entries": [{**self.entry, "minutes": 45}]}, "owner")
        row, = self.log().for_lot(self.lot, actor="owner")
        self.assertEqual(("source-changed", 3000, 45),
                         (row["status"], row["booking"].value().cents, row["current_minutes"]))
        correction = str(uuid4())
        with self.assertRaises(ValueError):
            log.confirm_correction(self.lot, self.ids[-1], correction, actor="owner", reviewed=review,
                                   expected_revision=0)
        fresh = log.review(*self.ids, actor="owner")
        args = dict(actor="owner", reviewed=fresh, expected_revision=0)
        first = log.confirm_correction(self.lot, self.ids[-1], correction, **args)
        self.assertEqual(first, self.log().confirm_correction(self.lot, self.ids[-1], correction, **args))
        row, = self.log().for_lot(self.lot, actor="owner")
        self.assertEqual(("confirmed", 2250, -750),
                         (row["status"], row["booking"].value().cents, first["delta_cents"]))
        self.assertEqual(60, row["record"]["source"]["minutes"])
        self.assertEqual(1, len(row["record"]["revisions"]))

    def test_inaccessible_or_removed_source_never_discloses_or_zeroes_cost(self):
        log = self.log()
        with self.assertRaises(ValueError):
            log.review(*self.ids, actor="unrelated")
        review = log.review(*self.ids, actor="owner")
        log.confirm(self.lot, *self.ids, actor="owner", reviewed=review, hourly_cents=3000)
        self.assertEqual([{"status": "source-unavailable"}], log.for_lot(self.lot, actor="unrelated"))
        other = self.objects.create({"name": "Kiste", "type": "item"}, "owner")["object_id"]
        with self.assertRaises(ValueError):
            log.confirm(other, *self.ids, actor="owner", reviewed=review, hourly_cents=3000)
        self.todo.soft_delete(self.task, "owner")
        self.assertEqual([{"status": "source-unavailable"}], self.log().for_lot(self.lot, actor="owner"))
        self.assertEqual(3000, log._read()[self.ids[-1]]["hourly_cents"])

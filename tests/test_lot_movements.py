"""Transactional lot fixtures using the application lock and a temporary JSON file."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib import import_module
import json
from pathlib import Path
import sys
import tempfile
from threading import Barrier
from types import ModuleType
import unittest

root = Path(__file__).resolve().parents[1]
# Use real standard-library modules without starting the Flask app or its background workers.
for module_name, path in (("lot_fixture_app", root / "app"), ("lot_fixture_app.library", root / "app/library")):
    module = ModuleType(module_name)
    module.__path__ = [str(path)]
    sys.modules[module_name] = module
core = import_module("lot_fixture_app.library.lot_mass_balance")
movements = import_module("lot_fixture_app.library.lot_movements")
AT = datetime(2026, 11, 30, 18, tzinfo=timezone.utc)


class JsonFixture:
    def __init__(self, path):
        self.directory = path
        self.lock_path = path / ".library-write.lock"
        self.path = path / "state.json"

    def _read(self):
        return json.loads(self.path.read_text()) if self.path.is_file() else {"locations": [{"location_id": "shelf-1"}]}

    def _write(self, state):
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(state), encoding="utf-8")
        temp.replace(self.path)


class LotMovementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = JsonFixture(Path(temp.name))
        self.ledger = movements.LotMovementLog(self.store)
        self.ordered = core.Mass(100_000, "entered", "order-line")
        self.delivered = core.Mass(100_000, "weighed", "receiving-scale")
        self.outputs = (("scrap", core.Mass(60_000, "weighed", "scrap-scale")), ("box", None))

    def receive(self):
        return self.ledger.confirm_receipt("receipt-1", "pallet", self.ordered, self.delivered, actor="warehouse", at=AT)

    def test_receipt_and_split_are_atomic_and_replay_safe_across_restart(self):
        first = self.receive()
        self.assertEqual(first, self.receive())
        before = self.store.path.read_bytes()
        preview, revision = self.ledger.preview_split("pallet", self.outputs, actor="warehouse", at=AT)
        self.assertEqual(40_000, dict(preview.outputs)["box"].grams)
        self.assertEqual(before, self.store.path.read_bytes(), "a preview must not book data")
        event = self.ledger.confirm_split("positive-split", "pallet", self.outputs,
                                          actor="warehouse", at=AT, expected=revision)
        reopened = movements.LotMovementLog(JsonFixture(self.store.directory))
        self.assertEqual(event, reopened.confirm_split("positive-split", "pallet", self.outputs,
                                                        actor="warehouse", at=AT, expected=revision))
        self.assertEqual(("pallet",), reopened.lineage("box", upstream=True))
        self.assertEqual(("box", "scrap"), reopened.lineage("pallet"))
        self.assertEqual([{"location_id": "shelf-1"}], self.store._read()["locations"])

    def test_receipt_family_is_bounded_exact_and_read_only(self):
        self.receive()
        self.ledger.confirm_receipt("other-receipt", "other", self.ordered, self.delivered, actor="warehouse", at=AT)
        _, revision = self.ledger.preview_split("pallet", self.outputs, actor="warehouse", at=AT)
        self.ledger.confirm_split("positive-split", "pallet", self.outputs, actor="warehouse", at=AT, expected=revision)
        before = self.store.path.read_bytes()
        self.assertEqual(("pallet", "box", "scrap"), self.ledger.receipt_family("pallet", limit=3))
        self.assertEqual(("other",), self.ledger.receipt_family("other"))
        with self.assertRaisesRegex(ValueError, "exceeds"):
            self.ledger.receipt_family("pallet", limit=2)
        with self.assertRaisesRegex(ValueError, "confirmed receipt"):
            self.ledger.receipt_family("box")
        self.assertEqual(before, self.store.path.read_bytes())

    def test_receipt_family_refuses_a_child_assigned_to_another_creation(self):
        self.receive()
        self.ledger.confirm_receipt("other-receipt", "other", self.ordered, self.delivered, actor="warehouse", at=AT)
        _, revision = self.ledger.preview_split("pallet", self.outputs, actor="warehouse", at=AT)
        self.ledger.confirm_split("positive-split", "pallet", self.outputs, actor="warehouse", at=AT, expected=revision)
        state = self.store._read()
        state["lot_provenance"]["events"]["positive-split"]["outputs"]["other"] = {}
        self.store._write(state)
        before = self.store.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Contradictory"):
            self.ledger.receipt_family("pallet")
        self.assertEqual(before, self.store.path.read_bytes())

    def test_unreviewed_timeline_filters_scoped_incidents_before_pagination(self):
        self.receive()
        self.ledger.confirm_receipt("other-receipt", "other", self.ordered, self.delivered, actor="warehouse", at=AT)
        _, revision = self.ledger.preview_split("pallet", self.outputs, actor="warehouse", at=AT)
        self.ledger.confirm_split("positive-split", "pallet", self.outputs,
                                  actor="warehouse", at=AT, expected=revision)
        for i in range(22):
            self.ledger.confirm_incident(f"incident-{i:02}", "box", "damage", f"CASE-{i:02}", actor="warehouse", at=AT)
        self.ledger.confirm_incident("external-incident", "other", "damage", "OTHER", actor="warehouse", at=AT)
        self.ledger.confirm_incident_review("review-1", "box", "incident-21", "undetermined",
                                            actor="reviewer", at=AT, expected=None)
        before = self.store.path.read_bytes()
        page = self.ledger.describe("scrap", timeline_page=1, unreviewed_only=True)["timeline"]
        self.assertEqual((21, 2, "pallet"), (page["count"], page["last_page"], page["root_id"]))
        self.assertEqual("incident-20", page["rows"][0]["id"])
        second = self.ledger.describe("pallet", timeline_page=2, unreviewed_only=True)["timeline"]
        self.assertEqual(["incident-00"], [row["id"] for row in second["rows"]])
        cases, more = self.ledger.find_incidents("CASE-00")
        self.assertFalse(more)
        self.assertEqual("incident-00", cases[0]["event_id"])
        focused = self.ledger.describe("box", focus=cases[0]["event_id"])["timeline"]
        self.assertEqual((2, "incident-00"), (focused["page"], focused["focus"]))
        self.assertEqual("incident-00", focused["rows"][-1]["id"])
        for lot in ("scrap", "other"):
            with self.subTest(lot=lot), self.assertRaises(ValueError):
                self.ledger.describe(lot, focus="incident-00")
        all_incidents = self.ledger.describe("box", timeline_page=1, incidents_only=True)["timeline"]
        self.assertEqual(22, all_incidents["count"])
        self.assertEqual("incident-21", all_incidents["rows"][0]["id"])
        self.assertEqual(before, self.store.path.read_bytes())

    def test_one_case_can_open_older_results_without_repeating_newer_rows(self):
        self.receive()
        for i in range(27):
            self.ledger.confirm_incident(f"desk-{i:02}", "pallet", "damage", "CASE-SHARED",
                                         actor="warehouse", at=AT)
        first, more = self.ledger.find_incidents("case-shared")
        self.assertTrue(more)
        self.assertEqual([f"desk-{i:02}" for i in range(26, 1, -1)], [r["event_id"] for r in first])
        self.ledger.confirm_incident("desk-28", "pallet", "damage", "CASE-SHARED", actor="warehouse", at=AT)
        self.ledger.confirm_incident("other-case", "pallet", "damage", "CASE-OTHER", actor="warehouse", at=AT)
        self.ledger.confirm_incident_review("original-check", "pallet", "desk-00", "confirmed",
                                            actor="reviewer", at=AT, expected=None)
        self.ledger.confirm_incident_review("revised-check", "pallet", "desk-00", "undetermined",
                                            actor="reviewer", at=AT, expected="original-check")
        before = self.store.path.read_bytes()
        tail, more = self.ledger.find_incidents(after=first[-1]["event_id"])
        self.assertFalse(more)
        self.assertEqual(["desk-01", "desk-00"], [r["event_id"] for r in tail])
        self.assertEqual([None, "Nicht feststellbar"], [r["review_outcome"] for r in tail])
        self.assertNotIn("reviewer", str(tail))
        for invalid in ("receipt-1", "unknown", "../unknown"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.ledger.find_incidents(after=invalid)
        with self.assertRaises(ValueError):
            self.ledger.find_incidents("CASE-OTHER", after=first[-1]["event_id"])
        self.assertEqual(before, self.store.path.read_bytes())

    def test_measurement_preserves_original_rest_and_shows_difference(self):
        self.receive()
        _, revision = self.ledger.preview_split("pallet", self.outputs, actor="warehouse", at=AT)
        self.ledger.confirm_split("split-1", "pallet", self.outputs, actor="warehouse", at=AT, expected=revision)
        result = self.ledger.confirm_measurement("weigh-1", "box", core.Mass(38_500, "weighed", "later-scale"),
                                                 actor="checker", at=AT, expected_reference="box")
        self.assertEqual(-1500, result["difference_grams"])
        state = self.store._read()["lot_provenance"]
        self.assertEqual("calculated", state["events"]["split-1"]["outputs"]["box"]["provenance"])
        self.assertEqual("weighed", state["lots"]["box"]["mass"]["provenance"])

    def test_repack_keeps_original_supplier_receipt_when_parts_are_later_created(self):
        ordered_a = core.Mass(100_000, "entered", "supplier-a-order")
        actual_a = core.Mass(100_000, "weighed", "supplier-a-weighing")
        self.ledger.confirm_receipt("receipt-a", "pallet-a", ordered_a, actual_a, actor="warehouse", at=AT)
        ordered_b = core.Mass(55_000, "entered", "supplier-b-order")
        actual_b = core.Mass(55_000, "weighed", "supplier-b-weighing")
        self.ledger.confirm_receipt("receipt-b", "pallet-b", ordered_b, actual_b, actor="warehouse", at=AT)
        existing = self.store._read()
        # Carrier identities are canonical locations, distinct from material lot IDs.
        existing["locations"].extend([{"location_id": "carrier-a"}, {"location_id": "carrier-b"}])
        self.store._write(existing)

        def split(source, outputs, event_id):
            _, revision = self.ledger.preview_split(source, outputs, actor="warehouse", at=AT)
            self.ledger.confirm_split(event_id, source, outputs, actor="warehouse", at=AT, expected=revision)

        split("pallet-a", (("box-a1", core.Mass(100_000, "weighed", "whole-box")),), "unload-a")
        self.ledger.confirm_handling("pack-a", "box-a1", "carrier-a", actor="picker", at=AT, expected_location=None)
        before = self.store._read()["lot_provenance"]
        repack = self.ledger.confirm_handling("repack-b", "box-a1", "carrier-b", actor="picker", at=AT,
                                              expected_location="carrier-a")
        after = self.store._read()["lot_provenance"]
        self.assertEqual(before["edges"], after["edges"])
        self.assertEqual(sum(r["mass"]["grams"] for r in before["lots"].values() if not r["spent_by"]),
                         sum(r["mass"]["grams"] for r in after["lots"].values() if not r["spent_by"]))
        self.assertEqual(repack, self.ledger.confirm_handling("repack-b", "box-a1", "carrier-b", actor="picker",
                                                             at=AT, expected_location="carrier-a"))
        with self.assertRaisesRegex(ValueError, "meantime"):
            self.ledger.confirm_handling("stale", "box-a1", None, actor="picker", at=AT, expected_location="carrier-a")
        self.assertIn("carrier-b", {event["to_location"] for event in self.ledger.handling_events("box-a1")})
        split("box-a1", (("board", core.Mass(100_000, "weighed", "board-scale")),), "open-box-a")
        split("board", (("ram", core.Mass(10_000, "weighed", "ram-scale")),
                        ("remainder", core.Mass(90_000, "weighed", "remainder-scale"))), "dismantle-a")
        self.assertEqual(("board", "box-a1", "pallet-a"), self.ledger.lineage("ram", upstream=True))
        events = self.store._read()["lot_provenance"]["events"]
        self.assertEqual("supplier-a-order", events["receipt-a"]["order"]["reference"])
        self.assertNotIn("pallet-b", self.ledger.lineage("ram", upstream=True))

    def test_two_confirmations_cannot_both_consume_the_same_input(self):
        self.receive()
        _, revision = self.ledger.preview_split("pallet", self.outputs, actor="warehouse", at=AT)
        start = Barrier(2)

        def post(event_id):
            start.wait(timeout=5)
            adapter = movements.LotMovementLog(JsonFixture(self.store.directory))
            try:
                adapter.confirm_split(event_id, "pallet", self.outputs, actor="warehouse", at=AT, expected=revision)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual([False, True], sorted(pool.map(post, ("split-A", "split-B"))))
        self.assertEqual(2, len(self.store._read()["lot_provenance"]["events"]))

    def test_unreviewed_or_out_of_tolerance_change_remains_unbooked(self):
        self.receive()
        proposed = (("one", core.Mass(80_000, "weighed", "scale-2")),)
        preview, rev = self.ledger.preview_split("pallet", proposed, actor="warehouse", at=AT)
        self.assertEqual("review", preview.status)
        with self.assertRaisesRegex(ValueError, "requires separate review"):
            self.ledger.confirm_split("not-ok", "pallet", proposed, actor="warehouse", at=AT, expected=rev)
        with self.assertRaisesRegex(ValueError, "preview"):
            self.ledger.confirm_split("not-reviewed", "pallet", self.outputs, actor="warehouse", at=AT, expected=rev)
        self.assertEqual({"receipt-1"}, set(self.store._read()["lot_provenance"]["events"]))

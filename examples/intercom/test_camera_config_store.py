"""Only temporary station state, no camera or network stack."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest

from camera_config_store import CameraConfigStore
from camera_plan import PlannedCamera


class CameraConfigStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.store = CameraConfigStore(self.directory, "door")

    def plan(self, name, station="door"):
        return json.dumps({
            "schema": 1, "type": "onvif-camera-setup", "station_id": station,
            "camera": {"name": name, "address": "192.168.10.11", "https_port": 8090},
        }).encode()

    def test_preview_does_not_change_runtime_camera_and_confirm_survives_restart(self):
        plan = self.plan("Eingang")
        review = self.store.preview(plan)
        self.assertIsNone(self.store.current())
        with self.assertRaises(ValueError):
            self.store.confirm(plan + b"\n", review)
        self.assertIsNone(self.store.current())
        self.store.confirm(plan, review)
        reopened = CameraConfigStore(self.directory, "door")
        self.assertEqual(PlannedCamera("Eingang", "192.168.10.11", 8090), reopened.current())
        same = reopened.preview(plan)
        reopened.confirm(plan, same)
        self.assertEqual(same, reopened.preview(plan))
        with self.assertRaises(ValueError):
            reopened.preview(self.plan("Andere Station", "other"))
        with self.assertRaises(ValueError):
            CameraConfigStore(self.directory, "other")
        self.assertEqual(same, reopened.preview(plan))

    def test_only_one_of_two_confirmations_for_the_same_revision_commits(self):
        gate, first, second = Barrier(2, timeout=3), self.plan("Links"), self.plan("Rechts")
        instances = (self.store, CameraConfigStore(self.directory, "door"))

        def attempt(store, plan):
            review = store.preview(plan)
            gate.wait()
            try:
                return store.confirm(plan, review)
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, instances, (first, second)))
        winners = [camera for camera in outcomes if camera is not None]
        self.assertEqual([self.store.current()], winners)
        self.assertIn(winners[0].name, {"Links", "Rechts"})

    def test_reverting_to_original_value_does_not_revive_old_confirmation(self):
        plan, alternate, next_plan = (self.plan(name) for name in ("Alt", "Zwischenstand", "Neu"))
        self.store.confirm(plan, self.store.preview(plan))
        stale = self.store.preview(next_plan)
        self.store.confirm(alternate, self.store.preview(alternate))
        self.store.confirm(plan, self.store.preview(plan))
        with self.assertRaises(ValueError):
            self.store.confirm(next_plan, stale)
        self.assertEqual("Alt", self.store.current().name)

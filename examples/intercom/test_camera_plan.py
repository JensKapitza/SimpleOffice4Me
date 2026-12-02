import json
import unittest

from camera_plan import LocalCameraImport, PlannedCamera, read_plan


class CameraPlanTest(unittest.TestCase):
    def setUp(self):
        self.value = {"schema": 1, "type": "onvif-camera-setup", "station_id": "tuer-1",
                      "camera": {"name": "Eingang", "address": "192.168.1.10", "https_port": 8090}}
        self.writes = []
        self.current = PlannedCamera("Alt", "192.168.1.11", 443)
        self.service = LocalCameraImport("tuer-1", lambda: self.current, self.writes.append)

    def test_preview_showing_current_does_not_write_and_confirm_applies_exact_plan(self):
        plan = json.dumps(self.value).encode()
        review = self.service.preview(plan)
        self.assertEqual(self.current, review.current)
        self.assertEqual([], self.writes)
        self.assertEqual(PlannedCamera("Eingang", "192.168.1.10", 8090), review.proposed)
        self.assertEqual(review.proposed, self.service.confirm(plan, review))
        self.assertEqual([review.proposed], self.writes)

    def test_changed_plan_or_local_setting_cannot_apply_previous_approval(self):
        plan = json.dumps(self.value).encode()
        review = self.service.preview(plan)
        with self.assertRaises(ValueError):
            self.service.confirm(plan + b"\n", review)
        self.current = None
        with self.assertRaises(ValueError):
            self.service.confirm(plan, review)
        self.assertEqual([], self.writes)

    def test_wrong_station_secret_doubled_field_and_external_target_rejected(self):
        plan = json.dumps(self.value).encode()
        with self.assertRaises(ValueError):
            read_plan(plan, "flur-3")
        with self.assertRaises(ValueError):
            read_plan(plan.replace(b'"schema": 1', b'"schema": 2, "schema": 1'), "tuer-1")
        for key, value in (("password", "not-allowed"), ("address", "1.1.1.1"), ("https_port", True)):
            modified = self.value | {"camera": self.value["camera"] | {key: value}}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.service.preview(json.dumps(modified).encode())
        self.assertEqual([], self.writes)

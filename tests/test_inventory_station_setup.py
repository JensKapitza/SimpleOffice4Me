"""Check the public Flask setup export against the actual Debian reader."""
import importlib.util
from pathlib import Path

from werkzeug.datastructures import MultiDict

from app import app
from tests.http_api_fixture import PublicHttpTestCase


SETUP = "/inventory/capture/intake/station-setup"


class InventoryStationSetupTests(PublicHttpTestCase):
    def test_authenticated_export_matches_the_station_reader(self):
        intake = self.client.get("/inventory/capture/intake")
        self.assertEqual(200, intake.status_code)
        self.assertIn(SETUP, intake.get_data(as_text=True))
        downloaded = self.client.post(
            SETUP, data={"station_id": "lager-1", "scanner": "usb-hid"}, headers=self._csrf_headers(self.client, SETUP)
        )
        self.assertEqual(200, downloaded.status_code)
        self.assertEqual("application/json", downloaded.mimetype)
        self.assertEqual('attachment; filename="plan.json"', downloaded.headers["Content-Disposition"])
        self.assertIn("no-store", downloaded.headers["Cache-Control"])
        self.assertEqual({"schema": 1, "station_id": "lager-1", "scanner": "usb-hid"}, downloaded.json)
        reader = Path(__file__).resolve().parents[1] / "hardware/mini-station/station_health.py"
        spec = importlib.util.spec_from_file_location("station_health_for_export_test", reader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        plan = Path(app.config["DOCUMENT_ROOT"]) / "plan.json"
        plan.write_bytes(downloaded.data)
        self.assertEqual(
            {"setup_plan": "valid", "station_id": "lager-1", "scanner_requested": "usb-hid"},
            module.first_boot_plan(plan),
        )

    def test_block_unauthenticated_missing_csrf_and_invalid_forms(self):
        anonymous = app.test_client()
        self.assertEqual(302, anonymous.get(SETUP).status_code)
        self.assertGreaterEqual(anonymous.post(SETUP).status_code, 300)
        valid = {"station_id": "lager-1", "scanner": "none"}
        rejected = self.client.post(SETUP, data=valid)
        self.assertEqual(403, rejected.status_code)
        headers = self._csrf_headers(self.client, SETUP)
        for data in (
            {**valid, "wifi_password": "synthetic-do-not-reflect"},
            {**valid, "scanner": "camera"},
            {**valid, "station_id": "not valid"},
            MultiDict([("station_id", "lager-1"), ("station_id", "lager-2"), ("scanner", "none")]),
        ):
            with self.subTest(data=data):
                response = self.client.post(SETUP, data=data, headers=headers)
                self.assertEqual(400, response.status_code)
                self.assertNotIn("Content-Disposition", response.headers)
                self.assertNotIn("synthetic-do-not-reflect", response.get_data(as_text=True))
        self.assertEqual("none", self.client.post(SETUP, data=valid, headers=headers).json["scanner"])

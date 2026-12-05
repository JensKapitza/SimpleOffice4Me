"""Check the public Flask setup export against the actual Debian reader."""
import importlib.util
from pathlib import Path

from werkzeug.datastructures import MultiDict

from app import app
from tests.http_api_fixture import PublicHttpTestCase


SETUP = "/inventory/capture/intake/station-setup"


class InventoryStationSetupTests(PublicHttpTestCase):
    def test_image_selection_help_matches_build_profiles_without_modifying_plan_schema(self):
        from bs4 import BeautifulSoup
        response = self.client.get(SETUP)
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        guide = page.select_one("details#station-image-help")
        self.assertIsNotNone(guide.select_one("summary"))
        items = guide.select("dt,dd")
        self.assertEqual("Pi Zero 2 W / Pi 3 B / Pi 3 B+", items[0].get_text(strip=True))
        self.assertEqual("trixie-arm64", items[1].code.text)
        self.assertEqual("Pi 5", items[2].get_text(strip=True))
        self.assertEqual("forky-arm64-preview", items[3].code.text)
        self.assertIn("Zero WH", items[4].text)
        self.assertEqual("trixie-armel-zero", items[5].code.text)
        self.assertIn("Pi 1", items[6].text)
        self.assertIsNone(items[7].code)
        self.assertRegex(items[7].text, r"No SD image|kein SD-Abbild")
        self.assertEqual("x64 PC / VM", items[8].get_text(strip=True))
        self.assertEqual("trixie-amd64-test", items[9].code.text)
        builder = "https://github.com/JensKapitza/SimpleOffice4Me/actions/workflows/pi-ministation-image.yml"
        zero = page.select_one('[data-board-reference="armel-zero"]')
        x64 = page.select_one('[data-board-reference="amd64"]')
        self.assertEqual(builder, zero.a["href"])
        self.assertEqual(builder, x64.a["href"])
        self.assertEqual("trixie-armel-zero-sd-test", zero.code.text)
        self.assertEqual("mini-station-trixie-amd64-test", x64.code.text)
        self.assertIsNone(page.select_one('[data-board-reference="legacy"]'))
        self.assertFalse(guide.select("form, input, select, script"))
        self.assertIsNone(page.select_one('input[name="image_profile"]'))

    def test_state_report_picker_has_no_upload_form(self):
        from bs4 import BeautifulSoup
        response = self.client.get(SETUP)
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        section = page.select_one("[data-station-status]")
        field = section.select_one("[data-status-file]")
        self.assertEqual("file", field["type"])
        self.assertNotIn("name", field.attrs)
        self.assertIsNone(field.find_parent("form"))
        self.assertEqual("polite", section.select_one("[data-status-message]")["aria-live"])
        self.assertTrue(section.select_one("[data-status-details]").has_attr("hidden"))
        self.assertIsNotNone(page.select_one('script[src$="/js/inventory_station_status.js"]'))

    def test_wifi_capability_report_is_a_local_file_picker_not_a_form(self):
        from bs4 import BeautifulSoup
        response = self.client.get(SETUP)
        self.assertEqual(200, response.status_code)
        page = BeautifulSoup(response.data, "html.parser")
        section = page.select_one("[data-station-wifi-capabilities]")
        field = section.select_one("[data-capabilities-file]")
        self.assertEqual("file", field["type"])
        self.assertNotIn("name", field.attrs)
        self.assertIsNone(field.find_parent("form"))
        self.assertTrue(section.select_one("[data-capabilities-details]").has_attr("hidden"))
        self.assertIn("wifi_capabilities.py", section.code.text)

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

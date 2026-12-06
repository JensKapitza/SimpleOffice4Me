"""Use the authenticated Local Extras form without contacting a camera."""
from unittest.mock import patch

from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict

from app import app
from tests.http_api_fixture import PublicHttpTestCase


SETUP = "/setup/optional"
DOWNLOAD = SETUP + "/onvif-plan"
FIXTURE = {
    "camera_name": "Eingang Nord",
    "camera_address": "192.168.10.11",
    "camera_port": "8090",
    "station_id": "haustuer",
}


class OnvifSetupHttpTest(PublicHttpTestCase):
    def _render_form(self, client):
        page = client.get(SETUP)
        self.assertEqual(200, page.status_code)
        return BeautifulSoup(page.data, "html.parser").select_one("#onvif form")

    def test_admin_can_export_exact_secret_free_plan_without_network(self):
        form = self._render_form(self.client)
        self.assertIsNotNone(form)
        self.assertEqual("post", form["method"])
        self.assertEqual(DOWNLOAD, form["action"])
        self.assertEqual(
            {"_csrf_token", *FIXTURE}, {element["name"] for element in form.select("input[name]")},
        )
        fields = {**FIXTURE, "_csrf_token": form.select_one('input[name="_csrf_token"]')["value"]}
        with patch("socket.socket.connect", side_effect=AssertionError("setup export must stay offline")):
            response = self.client.post(form["action"], data=fields)
        self.assertEqual(200, response.status_code)
        self.assertEqual("application/json", response.mimetype)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual(
            "attachment; filename=onvif-camera-setup.json", response.headers["Content-Disposition"],
        )
        self.assertEqual({
            "schema": 1, "type": "onvif-camera-setup", "station_id": "haustuer",
            "camera": {"name": "Eingang Nord", "address": "192.168.10.11", "https_port": 8090},
        }, response.get_json())

    def test_session_csrf_and_admin_scope_are_both_required(self):
        self.assertEqual(403, app.test_client().post(DOWNLOAD, data=FIXTURE).status_code)
        self.assertEqual(403, self.client.post(DOWNLOAD, data=FIXTURE).status_code)
        member = app.test_client()
        self._register(self.client, "camera-member")
        self._login(member, "camera-member")
        self.assertIsNone(self._render_form(member))
        response = member.post(DOWNLOAD, data=FIXTURE, headers=self._csrf_headers(member, SETUP))
        self.assertEqual(403, response.status_code)

    def test_rejects_bad_transport_and_form_before_export(self):
        headers = self._csrf_headers(self.client, SETUP)
        forms = (
            (DOWNLOAD, {**FIXTURE, "camera_address": "203.0.113.1"}, 400),
            (DOWNLOAD, {**FIXTURE, "camera_password": "must-not-be-exported"}, 400),
            (DOWNLOAD, MultiDict([*FIXTURE.items(), ("station_id", "other")]), 400),
            (DOWNLOAD + "?station_id=other", FIXTURE, 400),
            (DOWNLOAD, {**FIXTURE, "camera_name": "A" * 1100}, 413),
        )
        for path, data, status in forms:
            with self.subTest(path=path, status=status):
                response = self.client.post(path, data=data, headers=headers)
                self.assertEqual(status, response.status_code)
                self.assertNotIn("Content-Disposition", response.headers)
                self.assertNotIn(b"must-not-be-exported", response.data)
        self.assertEqual(415, self.client.post(DOWNLOAD, json=FIXTURE, headers=headers).status_code)

    def test_operator_approved_target_can_be_checked_but_not_replaced(self):
        import os

        with patch.dict(os.environ, {
            "SIMPLEOFFICE_ONVIF_PROBE_IP": "192.168.10.11",
            "SIMPLEOFFICE_ONVIF_PROBE_PORT": "8090",
            "SIMPLEOFFICE_ONVIF_PROBE_TLS_NAME": "camera.local",
        }), patch("app.onvif_approved_target.get_profiles", return_value=[
            {"token": "private-token", "name": "<Testkamera>", "video_encoding": "H264",
             "video_width": 640, "video_height": 360, "frame_rate_limit": 15},
        ]) as probe:
            page = BeautifulSoup(self.client.get(SETUP).data, "html.parser")
            form = page.select_one('form[action="/setup/optional/onvif-probe"]')
            self.assertIsNotNone(form)
            self.assertIn("192.168.10.11:8090", form.get_text())
            plan_form = page.select_one(f'form[action="{DOWNLOAD}"]')
            self.assertEqual("192.168.10.11", plan_form.select_one("#onvif-address")["value"])
            self.assertEqual("8090", plan_form.select_one("#onvif-port")["value"])
            self.assertNotIn("camera.local", str(plan_form))
            csrf = plan_form.select_one('input[name="_csrf_token"]')["value"]
            alternate = self.client.post(DOWNLOAD, data={
                **FIXTURE, "camera_address": "192.168.10.12", "_csrf_token": csrf,
            })
            self.assertEqual(200, alternate.status_code)
            self.assertEqual("192.168.10.12", alternate.get_json()["camera"]["address"])
            fields = {child["name"]: child["value"] for child in form.select("input")}
            route = form["action"]
            self.assertEqual(403, self.client.post(route, data={"approved_target": fields["approved_target"]}).status_code)
            self.assertEqual(400, self.client.post(route, data={**fields, "camera_address": "192.168.10.12"}).status_code)
            self.assertEqual(400, self.client.post(route, data={**fields, "approved_target": "192.168.10.12:8090:"}).status_code)
            member = app.test_client()
            self._register(self.client, "viewer")
            self._login(member, "viewer")
            self.assertNotIn(route.encode(), member.get(SETUP).data)
            self.assertEqual(403, member.post(route, data={**fields, "_csrf_token":
                                  self._csrf_headers(member, SETUP)["X-CSRF-Token"]}).status_code)
            probe.assert_not_called()
            response = self.client.post(route, data=fields)
            self.assertEqual(200, response.status_code)
            self.assertEqual("private, no-store", response.headers["Cache-Control"])
            self.assertIn(b"&lt;Testkamera&gt;", response.data)
            self.assertIn(b"H264", response.data)
            self.assertIn("640 × 360 px".encode(), response.data)
            self.assertTrue(b"15 Bilder/s" in response.data or b"15 fps" in response.data)
            self.assertNotIn(b"private-token", response.data)
            probe.assert_called_once_with("192.168.10.11", 8090, tls_name="camera.local")

    def test_probe_if_not_explicitly_configured_stays_off(self):
        import os

        route = SETUP + "/onvif-probe"
        with patch.dict(os.environ, {"SIMPLEOFFICE_ONVIF_PROBE_IP": ""}), \
                patch("app.onvif_approved_target.get_profiles") as probe:
            page = self.client.get(SETUP)
            self.assertNotIn(route.encode(), page.data)
            plan_form = BeautifulSoup(page.data, "html.parser").select_one(f'form[action="{DOWNLOAD}"]')
            self.assertNotIn("value", plan_form.select_one("#onvif-address").attrs)
            self.assertEqual("443", plan_form.select_one("#onvif-port")["value"])
            fields = {"approved_target": "192.168.10.11:8090:",
                      "_csrf_token": self._csrf_headers(self.client, SETUP)["X-CSRF-Token"]}
            self.assertEqual(404, self.client.post(route, data=fields).status_code)
            probe.assert_not_called()

    def test_private_ca_configuration_is_not_exported_and_invalid_file_does_not_connect(self):
        import os

        with patch.dict(os.environ, {
            "SIMPLEOFFICE_ONVIF_PROBE_IP": "192.168.10.11",
            "SIMPLEOFFICE_ONVIF_PROBE_CA_FILE": "private-operator-only-marker.pem",
        }), patch("app.onvif_approved_target.get_profiles") as probe:
            page = BeautifulSoup(self.client.get(SETUP).data, "html.parser")
            form = page.select_one('form[action="/setup/optional/onvif-probe"]')
            fields = {child["name"]: child["value"] for child in form.select("input")}
            response = self.client.post(form["action"], data=fields)
            self.assertEqual(200, response.status_code)
            self.assertTrue(any(term in response.data for term in (b"Kamera-CA-Datei", b"camera CA file")))
            export = self.client.post(DOWNLOAD, data={**FIXTURE, "_csrf_token": fields["_csrf_token"]})
            self.assertEqual(200, export.status_code)
            self.assertEqual({"camera", "schema", "station_id", "type"}, set(export.get_json()))
            for body in (str(page).encode(), response.data, export.data):
                self.assertNotIn(b"private-operator-only-marker.pem", body)
            probe.assert_not_called()

    def test_operator_reports_camera_failure_without_leaking_details(self):
        import os
        from app.onvif_media_probe import ProbeError

        with patch.dict(os.environ, {
            "SIMPLEOFFICE_ONVIF_PROBE_IP": "192.168.10.11",
            "SIMPLEOFFICE_ONVIF_PROBE_PORT": "443",
            "SIMPLEOFFICE_ONVIF_PROBE_TLS_NAME": "",
        }):
            page = BeautifulSoup(self.client.get(SETUP).data, "html.parser")
            form = page.select_one('form[action="/setup/optional/onvif-probe"]')
            fields = {child["name"]: child["value"] for child in form.select("input")}
            for reason, words in {
                "certificate": ("Zertifikat", "certificate"),
                "timeout": ("rechtzeitig", "in time"),
                "connection": ("HTTPS-Port", "HTTPS port"),
                "response": ("Profilliste", "profile list"),
                "credentials": ("Zugangsdaten", "credentials"),
            }.items():
                with self.subTest(reason=reason), patch(
                    "app.onvif_approved_target.get_profiles",
                    side_effect=ProbeError("internal-diagnostic-never-render", reason=reason),
                ):
                    response = self.client.post(form["action"], data=fields)
                    self.assertEqual(200, response.status_code)
                    self.assertTrue(any(word.encode() in response.data for word in words))
                    self.assertNotIn(b"internal-diagnostic-never-render", response.data)

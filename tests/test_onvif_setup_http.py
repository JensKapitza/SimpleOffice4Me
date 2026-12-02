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

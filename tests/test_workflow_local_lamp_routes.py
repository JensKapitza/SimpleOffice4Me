"""Real Flask authenticated lamp setup against a synthetic adapter."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from app import app
from app.settings_store import SettingsStore
from app.v3_jobs import JobStore
from app.workflow_local_lamp import settings
from tests.http_api_fixture import PublicHttpTestCase

PATH = "/automation-v3/local-lamp"
INDEX = "/automation-v3"
PROFILE = {
    "operation": "save", "revision": "", "address": "192.168.13.5", "hostname": "fritz.fixture",
    "unit_uid": "00001 0000001-1", "username": "fixture-router-account", "password": "fixture-router-password",
    "trust_pem": "", "source": "browser", "action": "on", "timeout_seconds": "120", "zone": "Europe/Berlin",
}


class LocalLampRouteTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config_file = Path(temp.name) / "app-config.json"
        p = patch("app.app_config_store.settings_path", return_value=self.config_file)
        p.start()
        self.addCleanup(p.stop)
        SettingsStore(self.root).save({"v3": {"v3.activity": True, "v3.automation": True, "v3.jobs": True}}, "owner")
        self.csrf = self._csrf_headers(self.client, INDEX)

    def _post(self, **data):
        return self.client.post(PATH, data=data, headers=self.csrf)

    def _profile(self):
        with app.app_context():
            return settings(self.root).load()

    def test_setup_disarmed_no_connection_and_no_credential_echo(self):
        gateway = Mock()
        with patch("app.workflow_local_lamp.LampGateway", gateway):
            self.assertEqual(self.client.post(PATH, data=PROFILE).status_code, 403)
            self.assertFalse(self.config_file.exists())
            self.assertEqual(self._post(**PROFILE).status_code, 303)
            p = self._profile()
            self.assertIsNotNone(p)
            self.assertFalse(p.enabled)
            self.assertNotIn(PROFILE["password"], self.config_file.read_text())
            self.assertIn("enc:v1:", self.config_file.read_text())
            page = self.client.get(INDEX)
            self.assertEqual(page.status_code, 200)
            self.assertIn("no-store", page.headers["Cache-Control"])
            self.assertIn(b"local-copy-lamp", page.data)
            self.assertIn(b"operation", page.data)
            self.assertNotIn(PROFILE["password"].encode(), page.data)
            self.assertNotIn(PROFILE["username"].encode(), page.data)
        gateway.assert_not_called()

    def test_explicit_enable_pause_peer_exclusion_and_stale_revision(self):
        self.assertEqual(self._post(**PROFILE).status_code, 303)
        first = self._profile()
        self.assertEqual(self._post(operation="arm", revision=first.revision).status_code, 303)
        armed = self._profile()
        self.assertTrue(armed.enabled)
        self.assertNotEqual(first.revision, armed.revision)
        self.assertEqual(self._post(operation="pause", revision=first.revision).status_code, 303)
        self.assertTrue(self._profile().enabled)
        self.assertEqual(self._post(operation="pause", revision=armed.revision).status_code, 303)
        self.assertFalse(self._profile().enabled)

        self._register(self.client, "other")
        other = app.test_client()
        self._login(other, "other")
        self.assertEqual(other.post(PATH, data={"operation": "arm", "revision": self._profile().revision},
                                    headers=self._csrf_headers(other, INDEX)).status_code, 403)
        self.assertNotIn(b"local-copy-lamp", other.get(INDEX).data)

    def test_read_only_check_verifies_only_saved_bulb(self):
        self.assertEqual(self._post(**PROFILE).status_code, 303)
        profile = self._profile()
        gateway = Mock()
        gateway.open_session.return_value = "abcd000000000001"
        gateway.read_unit.return_value = {
            "UID": PROFILE["unit_uid"], "unitType": "dimmableColorBulb", "isConnected": True, "isGroupUnit": False,
            "interfaces": {"onOffInterface": {"active": False, "state": "valid", "isLockedDeviceApi": False}},
        }
        with (patch("app.workflow_local_lamp.LampGateway", return_value=gateway),
              patch("app.workflow_local_lamp._SESSION", ("", "", 0.0))):
            self.assertEqual(self._post(operation="check", revision=profile.revision).status_code, 303)
        gateway.open_session.assert_called_once()
        gateway.read_unit.assert_called_once()
        gateway.write_state.assert_not_called()
        self.assertFalse(self._profile().enabled)
        self.assertEqual(JobStore(self.root).list(kind="automation.local_copy_lamp"), [])

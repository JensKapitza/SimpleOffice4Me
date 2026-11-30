"""Exercise session renewal boundaries for bundled Android motion reads."""
from app import app
from app.datalogger_store import DataLoggerStore
from tests.http_api_fixture import PublicHttpTestCase


class AndroidMotionSessionTest(PublicHttpTestCase):
    def test_bundled_reads_keep_the_permanent_cookie_without_skipping_authorization(self):
        app.config.update(SESSION_REFRESH_EACH_REQUEST=True)
        store = DataLoggerStore(app.config["DOCUMENT_ROOT"])
        channel = store.create_channel("Synthesized motion", "owner", unit="m/s²")
        page = "/datalogger/android-motion"
        preflight = page + "/authorize"
        data = f"/datalogger/channels/{channel}/data.json"
        native = {"User-Agent": "SimpleOffice4Me-Android/1"}
        csrf = self._csrf_headers(self.client, page)

        self.assertIn("Set-Cookie", self.client.get(page, headers=native).headers)
        response = self.client.post(preflight, headers={**native, **csrf})
        self.assertEqual(204, response.status_code)
        self.assertNotIn("Set-Cookie", response.headers)
        response = self.client.get(data, headers=native)
        self.assertEqual(200, response.status_code)
        self.assertNotIn("Set-Cookie", response.headers)
        self.assertIn("Set-Cookie", self.client.get(data).headers)
        remote = self.client.get(data, headers=native, environ_overrides={"REMOTE_ADDR": "192.0.2.9"})
        self.assertEqual(200, remote.status_code)
        self.assertIn("Set-Cookie", remote.headers)
        self.assertEqual(403, self.client.post(preflight, headers=native).status_code)
        self.assertEqual(403, self.client.post(
            preflight, headers={**native, **csrf}, environ_overrides={"REMOTE_ADDR": "192.0.2.9"}
        ).status_code)

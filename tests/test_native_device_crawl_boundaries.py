"""Keep native-only route access checks separate from generic page discovery."""
from tests.http_api_fixture import PublicHttpTestCase


class NativeDeviceCrawlBoundariesTests(PublicHttpTestCase):
    def test_android_motion_returns_forbidden_outside_direct_loopback(self):
        target = "/datalogger/android-motion"
        docker_peer = {"REMOTE_ADDR": "192.0.2.9"}
        self.assertEqual(200, self.client.get("/datalogger/", environ_overrides=docker_peer).status_code)
        denied = self.client.get(target, environ_overrides=docker_peer)
        self.assertEqual(403, denied.status_code)
        self.assertNotIn(b"data-motion-kind", denied.data)
        granted = self.client.get(target, environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(200, granted.status_code)
        self.assertEqual("private, no-store", granted.headers.get("Cache-Control"))
        self.assertIn(b"data-motion-kind", granted.data)

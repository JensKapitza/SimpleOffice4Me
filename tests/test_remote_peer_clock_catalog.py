"""Remote clock catalog tests with isolated application and peer state."""
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict

from app import app
from app.federation_trust_store import FederationTrustStore
from tests.federation_admin_ui_fixture import FederationAdminUiFixture


class PeerClockCatalogTests(FederationAdminUiFixture, unittest.TestCase):
    path = "/remote/apps"
    peer = "clock-reader-fixture"

    def configure(self, receive):
        data = {
            "peer_id": self.peer, "label": "Fixture", "enabled": "1",
            "base_url": "https://clock-reader.example.test", "_remote_clock_policy_form": "1",
        }
        if receive:
            data["remote_clock_receive"] = "1"
        self.assertEqual(self.client.post("/admin/federation/peers", data=data).status_code, 302)
        FederationTrustStore(self.root).set_trust(
            self.peer, trust_level="NORMAL", verification="VERIFIED_ADMIN",
        )

    def test_explicit_clock_request_is_separate_from_local_clock(self):
        self.configure(True)
        with patch("app.remote_apps.fetch_peer_clock", return_value={
            "version": 1, "kind": "clock", "time": "2026-12-13T04:30:01+05:30", "timezone": "IST",
        }) as fetch:
            page = self.client.get(self.path)
            self.assertEqual(page.status_code, 200)
            form = BeautifulSoup(page.data, "html.parser").select_one('form[action="/remote/apps/peer-clock"]')
            self.assertEqual(form.select_one("option[value='clock-reader-fixture']").get_text(), "Fixture (clock-reader-fixture)")
            self.assertNotIn(b"clock-reader.example.test", page.data)
            csrf = form.select_one("input[name='_csrf_token']")["value"]
            fetch.assert_not_called()
            app.config["TEST_CSRF_PROTECTION"] = True
            response = self.client.post(self.path + "/peer-clock", data={"peer": self.peer, "_csrf_token": csrf})
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.cache_control.no_store)
            content = BeautifulSoup(response.data, "html.parser")
            self.assertEqual(content.select_one("time[data-peer-clock]")["datetime"], "2026-12-13T04:30:01+05:30")
            self.assertIsNotNone(content.select_one("time[data-local-clock]"))
            fetch.assert_called_once_with(str(self.root), self.peer)
            response = self.client.post(self.path + "/peer-clock", data={"peer": self.peer})
            self.assertEqual(response.status_code, 403)
            response = self.client.post(self.path + "/peer-clock", data=MultiDict([
                ("peer", self.peer), ("peer", "other"), ("_csrf_token", csrf),
            ]))
            self.assertEqual(response.status_code, 400)
            fetch.assert_called_once()

    def test_revoked_or_non_admin_never_reaches_network(self):
        self.configure(False)
        with patch("app.federation_remote_clock_client.resolve_pinned_endpoint", side_effect=AssertionError("network")):
            response = self.client.post(self.path + "/peer-clock", data={"peer": self.peer, "_csrf_token": "fixture"})
            self.assertEqual(response.status_code, 403)
            self.assertNotIn(b"data-peer-clock", response.data)
            response = self.client.post(self.path + "/peer-clock", data={"peer": "https://example.test", "_csrf_token": "fixture"})
            self.assertEqual(response.status_code, 400)
        user = app.test_client()
        self.assertLess(user.post("/auth/login", data={
            "username": "federation-ui-user", "password": "federation-user-password",
        }).status_code, 400)
        with patch("app.remote_apps.fetch_peer_clock", side_effect=AssertionError("non-admin")):
            self.assertEqual(user.post(self.path + "/peer-clock", data={"peer": self.peer, "_csrf_token": "fixture"}).status_code, 403)

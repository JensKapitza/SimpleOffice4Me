"""Clock provider on the actual Flask routes and peer administration UI."""
from datetime import datetime
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import app
from app.federation_peer_auth import headers
from app.federation_store import FederationStore
from app.v2.federation_policy import FederationPolicyStore
from tests.federation_admin_ui_fixture import FederationAdminUiFixture


class FederationRemoteClockTests(FederationAdminUiFixture, unittest.TestCase):
    path = "/federation/v1/remote/clock"
    peer = "clock-fixture"
    token = "unique-clock-test-key"
    editor = "/admin/federation?view=peers&edit_peer=clock-fixture"

    def signed(self, *, peer=None, token=None):
        return headers(peer or self.peer, token or self.token, "GET", self.path)

    def form(self, client, *, token="", opt_in=False, enabled=True):
        data = {
            "peer_id": self.peer, "label": "Fixture", "token": token,
            "base_url": "https://clock-fixture.example.test",
            "policy_json": '{"chat":{"send":false},"remote_clock":{"future":"keep"}}',
            "_remote_clock_policy_form": "1",
        }
        if opt_in:
            data["remote_clock_send"] = "1"
        if enabled:
            data["enabled"] = "1"
        return client.post("/admin/federation/peers", data=data)

    def test_explicit_admin_opt_in_and_immediate_revocation(self):
        reader = app.test_client()
        self.assertEqual(302, self.form(self.client, token=self.token).status_code)
        now = datetime.fromisoformat("2026-12-13T04:30:01+05:30")
        with patch("app.federation_remote_clock.local_time", return_value=now) as probe:
            self.assertEqual(401, reader.get(self.path).status_code)
            self.assertEqual(403, reader.get(self.path, headers=self.signed()).status_code)
            probe.assert_not_called()
            self.assertEqual(302, self.form(self.client, opt_in=True).status_code)
            view = self.client.get(self.editor)
            self.assertEqual(200, view.status_code)
            checkbox = BeautifulSoup(view.data, "html.parser").select_one("#fed-remote-clock-share")
            self.assertTrue(checkbox.has_attr("checked"))
            current = FederationStore(self.root).get_peer(self.peer)
            self.assertEqual({"future": "keep", "send": True, "receive": False}, current["policy"]["remote_clock"])
            self.assertEqual({"send": False}, current["policy"]["chat"])

            policy = FederationPolicyStore(self.root)
            policy.block(self.peer, scope="metadata")
            self.assertEqual(403, reader.get(self.path, headers=self.signed()).status_code)
            policy.unblock(self.peer, scope="metadata")

            self.assertEqual(401, reader.get(self.path, headers=self.signed(token="wrong")).status_code)
            self.assertEqual(400, reader.get(self.path + "?target=unexpected", headers=self.signed()).status_code)
            probe.assert_not_called()
            packet = self.signed()
            reply = reader.get(self.path, headers=packet)
            self.assertEqual(200, reply.status_code)
            self.assertTrue(reply.cache_control.no_store)
            self.assertTrue(reply.cache_control.private)
            self.assertEqual({
                "version": 1, "kind": "clock", "time": "2026-12-13T04:30:01+05:30",
                "timezone": now.tzname(),
            }, reply.json)
            self.assertEqual(401, reader.get(self.path, headers=packet).status_code)

            self.assertEqual(302, self.form(self.client).status_code)
            self.assertEqual(403, reader.get(self.path, headers=self.signed()).status_code)
            self.assertEqual(302, self.form(self.client, opt_in=True, enabled=False).status_code)
            self.assertEqual(401, reader.get(self.path, headers=self.signed()).status_code)
            probe.assert_called_once()

    def test_non_admin_cannot_share_clock(self):
        user = app.test_client()
        response = user.post(
            "/auth/login",
            data={"username": "federation-ui-user", "password": "federation-user-password"},
        )
        self.assertLess(response.status_code, 400)
        self.assertEqual(403, self.form(user, token=self.token, opt_in=True).status_code)
        self.assertIsNone(FederationStore(self.root).get_peer(self.peer))

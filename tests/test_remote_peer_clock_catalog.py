"""Remote clock catalog tests with isolated application and peer state."""
from datetime import datetime, timezone
import os
import time
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from werkzeug.datastructures import MultiDict

from app import app
from app.federation_trust_store import FederationTrustStore
from app.v2.federation_policy import FederationPolicyStore
from tests.federation_admin_ui_fixture import FederationAdminUiFixture


class PeerClockCatalogTests(FederationAdminUiFixture, unittest.TestCase):
    path = "/remote/apps"
    peer = "clock-reader-fixture"

    def configure(self, receive, *, token=None):
        data = {
            "peer_id": self.peer, "label": "Fixture", "enabled": "1",
            "base_url": "https://clock-reader.example.test", "_remote_clock_policy_form": "1",
        }
        if receive:
            data["remote_clock_receive"] = "1"
        if token is not None:
            data["token"] = token
        self.assertEqual(self.client.post("/admin/federation/peers", data=data).status_code, 302)
        FederationTrustStore(self.root).set_trust(
            self.peer, trust_level="NORMAL", verification="VERIFIED_ADMIN",
        )

    def test_linux_profile_link_only_for_admin_on_linux_server(self):
        user = app.test_client()
        self.assertLess(user.post("/auth/login", data={
            "username": "federation-ui-user", "password": "federation-user-password",
        }).status_code, 400)
        with patch("app.remote_apps.linux_preset_host", return_value=True):
            admin_page = self.client.get(self.path)
            self.assertEqual(admin_page.status_code, 200)
            link = BeautifulSoup(admin_page.data, "html.parser").select_one("[data-linux-profile-settings]")
            self.assertIsNotNone(link)
            self.assertEqual(link["href"], "/admin/remote#linux-profiles")
            self.assertNotIn(b"data-linux-profile-settings", user.get(self.path).data)
            self.assertEqual(user.get("/admin/remote").status_code, 403)
        with patch("app.remote_apps.linux_preset_host", return_value=False):
            self.assertNotIn(b"data-linux-profile-settings", self.client.get(self.path).data)

    @unittest.skipUnless(os.name == "posix", "Deployment report uses POSIX file guards")
    def test_smart_report_is_shared_only_with_admin_and_expires(self):
        report = self.root / "smart-fixture.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        measured = int(time.time())
        report.write_text(f'{{"schema":1,"checked_at":{measured},"healthy":0}}', encoding="utf-8")
        user = app.test_client()
        self.assertLess(user.post("/auth/login", data={
            "username": "federation-ui-user", "password": "federation-user-password",
        }).status_code, 400)
        with patch.dict(os.environ, {"SIMPLEOFFICE_SMART_STATUS_FILE": str(report)}):
            page = self.client.get(self.path)
            self.assertEqual(200, page.status_code)
            self.assertIn(b'data-smart-health="0"', page.data)
            self.assertNotIn(str(report).encode(), page.data)
            response = self.client.get(self.path + "/capabilities")
            self.assertTrue(response.cache_control.no_store)
            self.assertEqual({"kind": "status", "status": "available",
                              "value": {"healthy": 0, "checked_at": measured}},
                             response.get_json()["capabilities"]["smart"])
            with patch("app.local_system_status._configured_smart_health", side_effect=AssertionError("non-admin read")):
                self.assertNotIn(b"data-smart-health", user.get(self.path).data)
                denied = user.get(self.path + "/capabilities?is_admin=1")
                self.assertEqual(200, denied.status_code)
                self.assertEqual({"kind": "status", "status": "unavailable"},
                                 denied.get_json()["capabilities"]["smart"])
            report.write_text('{"schema":1,"checked_at":1,"healthy":1}', encoding="utf-8")
            self.assertNotIn(b"data-smart-health", self.client.get(self.path).data)

    @unittest.skipUnless(os.name == "posix", "Deployment report uses POSIX file guards")
    def test_smart_snapshot_timestamp_and_exact_ttl_refresh_in_both_languages(self):
        report = self.root / "smart-utc-fixture.json"
        measured = int(time.time()) - 119
        report.write_text(f'{{"schema":1,"checked_at":{measured},"healthy":0}}', encoding="utf-8")
        stamp = datetime.fromtimestamp(measured, timezone.utc).isoformat(timespec="seconds")
        with patch.dict(os.environ, {"SIMPLEOFFICE_SMART_STATUS_FILE": str(report)}), patch(
                "app.local_system_status.time") as clock:
            for language, snapshot, refresh in (("de", "Stand beim Seitenaufruf", "Status aktualisieren"),
                                                ("en", "Snapshot at page load", "Refresh status")):
                with self.subTest(language=language):
                    with self.client.session_transaction() as state:
                        state["simpleoffice_language"] = language
                    clock.time.return_value = measured + 119
                    page = self.client.get(self.path)
                    self.assertTrue(page.cache_control.no_store)
                    soup = BeautifulSoup(page.data, "html.parser")
                    status = soup.select_one('[data-smart-status="available"]')
                    self.assertIsNotNone(status)
                    timestamp = status.select_one("time[data-smart-checked-at]")
                    self.assertIsNotNone(timestamp)
                    self.assertEqual(stamp, timestamp["datetime"])
                    self.assertEqual(stamp, timestamp.get_text(strip=True))
                    self.assertIn(snapshot, status.get_text())
                    self.assertNotIn("less than 2 minutes", status.get_text())
                    self.assertNotIn("weniger als 2 Minuten", status.get_text())
                    link = status.select_one("a[data-smart-refresh]")
                    self.assertIsNotNone(link)
                    self.assertEqual(self.path, link["href"])
                    self.assertEqual(refresh, link.get_text(strip=True))
                    self.assertEqual({"healthy": 0, "checked_at": measured}, self.client.get(
                        self.path + "/capabilities").get_json()["capabilities"]["smart"]["value"])
                    clock.time.return_value = measured + 120
                    expired = self.client.get(link["href"])
                    self.assertTrue(expired.cache_control.no_store)
                    fresh_dom = BeautifulSoup(expired.data, "html.parser")
                    self.assertIsNotNone(fresh_dom.select_one('[data-smart-status="unavailable"]'))
                    self.assertIsNone(fresh_dom.select_one("[data-smart-checked-at]"))
                    self.assertIsNone(fresh_dom.select_one("[data-smart-health]"))
                    self.assertEqual({"kind": "status", "status": "unavailable"}, self.client.get(
                        self.path + "/capabilities").get_json()["capabilities"]["smart"])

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

    def test_clock_only_label_is_specific_in_both_languages_without_fetching(self):
        self.configure(True)
        with patch("app.remote_apps.fetch_peer_clock", side_effect=AssertionError("network")) as fetch:
            for language, heading, button in (
                ("de", "Uhrzeit eines gekoppelten Peers", "Uhrzeit abrufen"),
                ("en", "Clock from a paired peer", "Request clock"),
            ):
                with self.subTest(language=language):
                    with self.client.session_transaction() as state:
                        state["simpleoffice_language"] = language
                    page = self.client.get(self.path + "?agent=local")
                    self.assertEqual(200, page.status_code)
                    dom = BeautifulSoup(page.data, "html.parser")
                    self.assertEqual(heading, dom.select_one("#peer-clock-title").get_text(strip=True))
                    form = dom.select_one('form[action="/remote/apps/peer-clock"]')
                    self.assertEqual(button, form.select_one("button").get_text(strip=True))
                    self.assertEqual("post", form["method"])
                    self.assertIsNotNone(dom.select_one("time[data-local-clock]"))
                    self.assertIsNone(dom.select_one("time[data-peer-clock]"))
                    self.assertNotIn(b"clock-reader.example.test", page.data)
            fetch.assert_not_called()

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

    def test_revocation_during_fetch_discards_reply_from_catalog(self):
        self.configure(True, token="fixture-clock-key")

        def revoke_during_read(_origin, _headers):
            FederationPolicyStore(self.root).block(self.peer, scope="metadata")
            return b'{"version":1,"kind":"clock","time":"2026-12-13T04:30:01+05:30","timezone":"IST"}'

        with patch("app.federation_remote_clock_client._read_clock", side_effect=revoke_during_read) as read:
            response = self.client.post(self.path + "/peer-clock", data={"peer": self.peer, "_csrf_token": "fixture"})
        self.assertEqual(403, response.status_code)
        self.assertTrue(response.cache_control.no_store)
        self.assertNotIn(b"data-peer-clock", response.data)
        self.assertNotIn(b"2026-12-13T04:30:01+05:30", response.data)
        read.assert_called_once()

    def test_transport_setup_failure_renders_private_unavailable_response(self):
        self.configure(True, token="fixture-clock-key")
        for failure in (OSError("resolver failed"), PermissionError("resolver denied")):
            with self.subTest(failure=failure), patch(
                "app.federation_remote_clock_client.resolve_pinned_endpoint", side_effect=failure,
            ) as resolve, patch("app.federation_remote_clock_client._connection_for") as factory:
                response = self.client.post(self.path + "/peer-clock", data={"peer": self.peer, "_csrf_token": "fixture"})
                self.assertEqual(502, response.status_code)
                self.assertTrue(response.cache_control.no_store)
                self.assertNotIn(b"data-peer-clock", response.data)
                self.assertNotIn(str(failure).encode(), response.data)
                resolve.assert_called_once()
                factory.assert_not_called()

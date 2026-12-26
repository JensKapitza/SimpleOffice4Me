"""Actual admin-route rendering with controlled discovery errors; no external DNS."""
import os
import ssl
import unittest
from unittest.mock import patch

from app import app
from app.federation_discovery_endpoint import _DNSCapacityError, _DNSResolutionTimeout, _TLSContextError
from app.federation_store import FederationStore
from tests.federation_admin_ui_fixture import FederationAdminUiFixture


class FederationDirectDiagnosisTests(FederationAdminUiFixture, unittest.TestCase):
    def test_direct_diagnosis_is_localized_without_exposing_raw_errors(self):
        store = FederationStore(self.root)
        store.save_peer("office-b", "Trusted Office B", "https://configured.example.test", "", enabled=True)
        target = "/admin/federation/peer-discovery/discover/direct"
        profile = {"peer_id": "not-created", "base_url": "https://advertised.example.test"}
        cases = (
            (_DNSCapacityError("raw-secret-sentinel"), "DNS-Prüfung derzeit ausgelastet", "DNS checks are busy"),
            (_DNSResolutionTimeout("raw-secret-sentinel"), "DNS-Zeitüberschreitung", "DNS lookup timed out"),
            (ValueError("peer endpoint cannot be resolved"), "DNS-Auflösung fehlgeschlagen", "DNS lookup failed"),
            (ValueError("DNS resolver worker unavailable"), "DNS-Auflösung fehlgeschlagen", "DNS lookup failed"),
            (_TLSContextError("raw-secret-sentinel"), "TLS konnte nicht eingerichtet werden", "TLS setup failed"),
            (ssl.SSLCertVerificationError("raw-secret-sentinel"), "TLS-Zertifikatsprüfung fehlgeschlagen", "TLS certificate verification failed"),
            (ValueError("peer discovery response has invalid HTTP framing"), "Federation-Antwort ungültig oder unvollständig", "Federation response invalid or incomplete"),
            (ValueError("peer discovery response must be a JSON object"), "Federation-Antwort ungültig oder unvollständig", "Federation response invalid or incomplete"),
            (ValueError("peer discovery response is too large"), "Federation-Antwort überschreitet die zulässige Größe", "Federation response exceeds the permitted size"),
            (ValueError("peer endpoint resolves to a forbidden network address"), "Dieses Netzwerkziel ist für die Discovery nicht zugelassen", "This network target is not permitted for discovery"),
            (ValueError("raw-secret-sentinel"), "Peer-Prüfung fehlgeschlagen", "Peer check failed"),
            (RuntimeError("raw-secret-sentinel"), "Peer-Prüfung fehlgeschlagen", "Peer check failed"),
        )
        for language in ("de", "en"):
            with self.client.session_transaction() as state:
                state["simpleoffice_language"] = language
            for error, de, en in cases:
                with self.subTest(language=language, error=type(error).__name__, category=de), patch(
                    "app.federation_discovery_endpoint.fetch_discovery_profile",
                    side_effect=[error, profile],
                ) as fetch:
                    response = self.client.post(target, data={"endpoint": "peer.example.test"}, follow_redirects=True)
                    self.assertEqual(200, response.status_code)
                    self.assertEqual(["https://peer.example.test"], [call.args[0] for call in fetch.call_args_list])
                    body = response.get_data(as_text=True)
                    self.assertIn(de if language == "de" else en, body)
                    self.assertNotIn("raw-secret-sentinel", body)
                    self.assertNotIn("advertised.example.test", body)
            with patch("app.federation_discovery_endpoint.fetch_discovery_profile",
                       side_effect=ConnectionRefusedError("raw-secret-sentinel")) as fetch:
                response = self.client.post(target, data={"endpoint": "https://peer.example.test"}, follow_redirects=True)
                self.assertEqual(200, response.status_code)
                self.assertEqual(1, fetch.call_count)
                body = response.get_data(as_text=True)
                self.assertIn("Dienst nicht erreichbar" if language == "de" else "Service unreachable", body)
                self.assertNotIn("raw-secret-sentinel", body)
        self.assertIsNone(store.get_peer("not-created"))
        peer = store.get_peer("office-b")
        self.assertEqual("https://configured.example.test", peer["base_url"])
        self.assertTrue(peer["enabled"])

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_DIRECT_DIAGNOSIS_BROWSER") == "1",
                         "Opt-in Chromium direct discovery acceptance")
    def test_direct_dns_error_after_keyboard_submit_is_localized_and_no_fallback(self):
        import threading
        from playwright.sync_api import expect, sync_playwright
        from werkzeug.serving import make_server

        cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        with make_server("127.0.0.1", 0, app, threaded=True) as server:
            origin = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    try:
                        for lang, action, message in (
                            ("de", "Prüfen & Kompatibilität testen", "DNS-Zeitüberschreitung"),
                            ("en", "Check & test compatibility", "DNS lookup timed out"),
                        ):
                            with self.client.session_transaction() as state:
                                state["simpleoffice_language"] = lang
                            cookie = self.client.get_cookie(cookie_name)
                            for width in (390, 1280):
                                with self.subTest(language=lang, width=width), browser.new_context(
                                    viewport={"width": width, "height": 844}, service_workers="block",
                                ) as context, patch(
                                    "app.federation_discovery_endpoint.fetch_discovery_profile",
                                    side_effect=_DNSResolutionTimeout("raw-secret-sentinel"),
                                ) as fetch:
                                    context.add_cookies([{"name": cookie_name, "value": cookie.value,
                                                          "url": origin}])
                                    page = context.new_page()
                                    page.route("**/*", lambda route: route.continue_()
                                               if route.request.url.startswith(origin + "/") else route.abort())
                                    page.goto(origin + "/admin/federation/peer-discovery")
                                    form = page.locator("form[action$='/discover/direct']")
                                    endpoint = form.locator("#direct-endpoint")
                                    expect(endpoint).to_have_attribute("data-so-help-ready", "1")
                                    help_id = endpoint.get_attribute("aria-describedby").split()[-1]
                                    help_control = form.locator(f'[id="{help_id}"][role="button"][tabindex="0"]')
                                    expect(help_control).to_be_visible()
                                    endpoint.fill("peer.example.test")
                                    endpoint.focus()
                                    page.keyboard.press("Tab")
                                    expect(help_control).to_be_focused()
                                    page.keyboard.press("Tab")
                                    expect(form.get_by_role("button", name=action, exact=True)).to_be_focused()
                                    page.keyboard.press("Enter")
                                    expect(page.get_by_text(message, exact=False)).to_be_visible()
                                    expect(page.locator("body")).not_to_contain_text("raw-secret-sentinel")
                                    self.assertEqual(["https://peer.example.test"],
                                                     [call.args[0] for call in fetch.call_args_list])
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
        self.assertIsNone(FederationStore(self.root).get_peer("not-created"))


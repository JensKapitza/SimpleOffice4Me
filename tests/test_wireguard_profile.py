"""Parser, temporary storage and admin HTTP contracts for WireGuard profiles."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import tempfile
import os
import threading
import unittest
from unittest.mock import patch
from werkzeug.serving import make_server

from werkzeug.security import generate_password_hash

from app import app, db
from app.wireguard_profile import DraftStore, ProfileError, parse_profile, update_profile


VALID = b"""[Interface]
PrivateKey = eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=
Address = 10.1.0.2/24
DNS = 10.1.0.1
Table = off
X-LocalMode = keep-this-value

[Peer]
PublicKey = eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXk=
PresharedKey = eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=
AllowedIPs = 10.2.0.0/16, 2001:db8::/32
Endpoint = vpn.example.test:51820
PersistentKeepalive = 25
"""


class WireGuardProfileTests(unittest.TestCase):
    def test_parse_hides_secrets_but_marks_unknown_values_without_returning_them(self):
        profile = parse_profile(VALID)
        self.assertEqual("10.1.0.2/24", profile.interface["Address"])
        self.assertEqual("10.2.0.0/16, 2001:db8::/32", profile.peers[0]["AllowedIPs"])
        self.assertEqual(2, len(profile.hidden_secrets))
        self.assertIn("Interface · X-LocalMode", profile.unsupported)
        self.assertNotIn("eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=", repr(profile))
        self.assertNotIn("keep-this-value", repr(profile))

    def test_export_changes_supported_values_and_preserves_secrets_and_unknown_lines(self):
        profile = parse_profile(VALID)
        output = update_profile(
            profile,
            {"Address": "10.1.0.3/24", "DNS": "1.1.1.1", "MTU": "1420", "Table": "off"},
            [{"PublicKey": "eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXk=", "AllowedIPs": "0.0.0.0/0", "Endpoint": "vpn.example.test:443",
              "PersistentKeepalive": "0"}],
        ).decode()
        self.assertIn("Address = 10.1.0.3/24", output)
        self.assertIn("AllowedIPs = 0.0.0.0/0", output)
        self.assertIn("PrivateKey = eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=", output)
        self.assertIn("PresharedKey = eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=", output)
        self.assertIn("X-LocalMode = keep-this-value", output)
        self.assertIn("Table = off", output)

    def test_empty_edited_field_removes_it_without_reordering_other_lines(self):
        profile = parse_profile(VALID)
        output = update_profile(profile, {"DNS": ""}, [{"Endpoint": ""}]).decode()
        self.assertNotIn("DNS =", output)
        self.assertNotIn("Endpoint =", output)
        self.assertLess(output.index("[Interface]"), output.index("[Peer]"))
        self.assertIn("X-LocalMode = keep-this-value", output)

    def test_hooks_are_detected_and_never_accepted_for_export(self):
        profile = parse_profile(VALID.replace(b"Table = off\n", b"Table = off\nPostUp = touch /tmp/owned\n"))
        self.assertEqual(("Interface · PostUp",), profile.hooks)
        with self.assertRaises(ProfileError):
            update_profile(profile, {"Address": "10.1.0.3/24"}, [profile.peers[0]])

    def test_malformed_and_oversized_profiles_are_rejected(self):
        for data in (
            VALID.replace(b"PrivateKey = eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=\n", b""),
            VALID + b"\n[Other]\nValue = x\n",
            VALID.replace(b"Address = 10.1.0.2/24", b"Address = 10.1.0.2/99"),
            VALID.replace(b"PublicKey = eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXk=", b"PublicKey = not-a-wireguard-key"),
            VALID + b"\x00",
            b"x" * (64 * 1024 + 1),
        ):
            with self.subTest(sample=data[:60]), self.assertRaises(ProfileError):
                parse_profile(data)

    def test_multiple_peer_sections_keep_order_and_independent_edits(self):
        two_peers = VALID + b"\n[Peer]\nPublicKey = eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXl5eXk=\nAllowedIPs = 192.0.2.0/24\n"
        profile = parse_profile(two_peers)
        self.assertEqual(2, len(profile.peers))
        output = update_profile(profile, {}, [
            {"AllowedIPs": "10.4.0.0/16"}, {"AllowedIPs": "192.0.2.0/24"},
        ]).decode()
        self.assertLess(output.index("10.4.0.0/16"), output.index("192.0.2.0/24"))

    def test_value_validation_rejects_bad_routes_endpoint_and_injection(self):
        profile = parse_profile(VALID)
        for values in (
            {"Address": "10.1.0.3/99"},
            {"Address": "10.1.0.3/24\nPostUp=evil"},
            {"MTU": "65536"},
        ):
            with self.subTest(values=values), self.assertRaises(ProfileError):
                update_profile(profile, values, [profile.peers[0]])
        with self.assertRaises(ProfileError):
            update_profile(profile, {}, [{**profile.peers[0], "Endpoint": "vpn.example.test:0"}])

    def test_existing_draft_lookup_rejects_untrusted_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = DraftStore(root / "drafts")
            draft_id = store.create(12, VALID)
            original = store.directory / f"{draft_id}.json"
            external = root / "external.json"
            external.write_bytes(original.read_bytes())
            linked_id = "a" * 32 if draft_id != "a" * 32 else "b" * 32
            link = store.directory / f"{linked_id}.json"
            link.symlink_to(external)
            missing_id = "c" * 32 if draft_id != "c" * 32 else "d" * 32
            for invalid in ("../external", str(external), missing_id, linked_id):
                for operation in (store.read, store.delete):
                    with self.subTest(draft_id=invalid, operation=operation.__name__), self.assertRaises(ProfileError):
                        operation(invalid, 12)
            self.assertTrue(link.is_symlink())
            self.assertEqual(original.read_bytes(), external.read_bytes())
            with self.assertRaises(ProfileError):
                store.delete(draft_id, 13)
            self.assertEqual(VALID, store.read(draft_id, 12))
            store.delete(draft_id, 12)
            self.assertFalse(original.exists())
            with self.assertRaises(ProfileError):
                store.read(draft_id, 12)

    def test_drafts_are_private_short_lived_and_scoped_to_creator(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            store = DraftStore(Path(directory) / "drafts", clock=lambda: now[0])
            draft_id = store.create(12, VALID)
            path = Path(directory) / "drafts" / f"{draft_id}.json"
            self.assertEqual(0o700, path.parent.stat().st_mode & 0o777)
            self.assertEqual(0o600, path.stat().st_mode & 0o777)
            self.assertEqual(VALID, store.read(draft_id, 12))
            with self.assertRaises(ProfileError):
                store.read(draft_id, 13)
            now[0] += 15 * 60 + 1
            with self.assertRaises(ProfileError):
                store.read(draft_id, 12)


class WireGuardProfileHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.previous = {key: app.config.get(key) for key in (
            "DATABASE", "DOCUMENT_ROOT", "INSTANCE_PATH", "SECRET_KEY", "TESTING", "TEST_CSRF_PROTECTION",
        )}
        app.config.update(DATABASE=str(self.root / "auth.sqlite3"), DOCUMENT_ROOT=str(self.root),
                          INSTANCE_PATH=str(self.root / "instance"), SECRET_KEY="wg-profile-test",
                          TESTING=True, TEST_CSRF_PROTECTION=False)
        with app.app_context():
            db.ensure_auth_database()
            conn = db.get_db()
            for username, admin in (("wg-admin", 1), ("wg-user", 0)):
                conn.execute(
                    "INSERT INTO user(username,password,is_admin,created_at,updated_at) "
                    "VALUES(?,?,?,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)",
                    (username, generate_password_hash(username), admin),
                )
            conn.commit()
        self.admin = app.test_client()
        self.user = app.test_client()
        self.admin.post("/auth/login", data={"username": "wg-admin", "password": "wg-admin"})
        self.user.post("/auth/login", data={"username": "wg-user", "password": "wg-user"})
        for client, token in ((self.admin, "a" * 40), (self.user, "u" * 40)):
            with client.session_transaction() as session:
                session["_csrf_token"] = token
        app.config["TEST_CSRF_PROTECTION"] = True

    def tearDown(self):
        app.config.update(self.previous)
        self.temp.cleanup()

    def test_admin_preview_redacts_secrets_and_export_downloads_original_plus_edits(self):
        with patch("app.wireguard_profiles_admin._drafts") as drafts:
            real = DraftStore(self.root / "drafts")
            drafts.return_value = real
            response = self.admin.post(
                "/admin/mini-services/wireguard-profiles/preview",
                data={"_csrf_token": "a" * 40, "profile": (BytesIO(VALID), "home.conf")},
                headers={"X-CSRF-Token": "a" * 40}, content_type="multipart/form-data",
            )
            self.assertEqual(200, response.status_code)
            html = response.get_data(as_text=True)
            self.assertNotIn("eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=", html)
            self.assertNotIn("keep-this-value", html)
            self.assertIn("no-store", response.headers["Cache-Control"])
            draft_id = next(iter(real.directory.glob("*.json"))).stem
            exported = self.admin.post(
                "/admin/mini-services/wireguard-profiles/export",
                data={"_csrf_token": "a" * 40, "draft_id": draft_id,
                      "interface_Address": "10.1.0.4/24", "peer_0_AllowedIPs": "10.3.0.0/16"},
                headers={"X-CSRF-Token": "a" * 40},
            )
            self.assertEqual(200, exported.status_code)
            body = exported.get_data(as_text=True)
            self.assertIn("Address = 10.1.0.4/24", body)
            self.assertIn("AllowedIPs = 10.3.0.0/16", body)
            self.assertIn("PrivateKey = eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg=", body)
            self.assertIn("X-LocalMode = keep-this-value", body)
            self.assertEqual("attachment; filename=wireguard-profile.conf", exported.headers["Content-Disposition"])

    def test_user_csrf_failure_and_hook_export_block(self):
        path = "/admin/mini-services/wireguard-profiles/preview"
        denied = self.user.post(path, data={"_csrf_token": "u" * 40})
        missing_csrf = self.admin.post(path, data={})
        self.assertEqual(403, denied.status_code)
        self.assertEqual(403, missing_csrf.status_code)
        with patch("app.wireguard_profiles_admin._drafts") as drafts:
            real = DraftStore(self.root / "drafts")
            drafts.return_value = real
            response = self.admin.post(
                path,
                data={"_csrf_token": "a" * 40,
                      "profile": (BytesIO(VALID.replace(b"Table = off\n", b"Table = off\nPreUp = ip route add default\n")), "hook.conf")},
                headers={"X-CSRF-Token": "a" * 40}, content_type="multipart/form-data",
            )
            self.assertEqual(200, response.status_code)
            html = response.get_data(as_text=True)
            self.assertIn("export is disabled", html.lower())
            self.assertNotIn("ip route add default", html)

    def test_profile_page_is_admin_only_and_mini_services_links_to_it(self):
        response = self.admin.get("/admin/mini-services/wireguard-profiles")
        self.assertEqual(200, response.status_code)
        self.assertIn(b"multipart/form-data", response.data)
        denied = self.user.get("/admin/mini-services/wireguard-profiles")
        self.assertEqual(403, denied.status_code)
        hub = self.admin.get("/admin/mini-services")
        self.assertEqual(200, hub.status_code)
        self.assertIn(b"/admin/mini-services/wireguard-profiles", hub.data)

    def test_upload_size_limit_rejects_before_profile_parser(self):
        with patch("app.wireguard_profiles_admin._drafts") as drafts:
            response = self.admin.post(
                "/admin/mini-services/wireguard-profiles/preview",
                data={"_csrf_token": "a" * 40, "profile": (BytesIO(b"x" * (200 * 1024)), "large.conf")},
                headers={"X-CSRF-Token": "a" * 40}, content_type="multipart/form-data",
            )
            self.assertEqual(413, response.status_code)
            drafts.return_value.create.assert_not_called()

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_WIREGUARD_PROFILE_BROWSER") == "1",
                         "Run through the named WireGuard profile Chromium acceptance")
    def test_mobile_and_desktop_profile_preview_redacts_keys_and_downloads(self):
        from playwright.sync_api import expect, sync_playwright

        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        cookie = self.admin.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
        self.assertIsNotNone(cookie)
        with patch("app.wireguard_profiles_admin._drafts", return_value=DraftStore(self.root / "browser-drafts")):
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    try:
                        for width in (390, 1280):
                            with self.subTest(width=width), browser.new_context(
                                viewport={"width": width, "height": 850}, service_workers="block",
                            ) as context:
                                context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": origin}])
                                page = context.new_page()
                                page.goto(origin + "/admin/mini-services/wireguard-profiles")
                                page.locator("#wireguard-profile").set_input_files({
                                    "name": "client.conf", "mimeType": "text/plain", "buffer": VALID,
                                })
                                page.get_by_role("button", name="Review profile").click()
                                expect(page.get_by_role("heading", name="WireGuard profile editor")).to_be_visible()
                                expect(page.locator("#interface-Address")).to_have_value("10.1.0.2/24")
                                private_value = "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg="
                                expect(page.locator("body")).not_to_contain_text(private_value)
                                page.locator("#interface-Address").fill("10.1.0.9/24")
                                with page.expect_download() as downloaded:
                                    page.get_by_role("button", name="Download new profile").click()
                                path = downloaded.value.path()
                                exported = Path(path).read_text(encoding="utf-8")
                                self.assertIn("Address = 10.1.0.9/24", exported)
                                self.assertIn("PrivateKey = " + private_value, exported)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

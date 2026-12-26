"""Parser, temporary storage and admin HTTP contracts for WireGuard profiles."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import tempfile
import os
import threading
import unittest
from unittest.mock import patch
from werkzeug.serving import make_server

from werkzeug.security import generate_password_hash

from app import app, db
from app.wireguard_profile import (
    DRAFT_TTL_SECONDS, MAX_DRAFT_RECORD_BYTES, MAX_PROFILE_BYTES, DraftStore,
    ProfileError, parse_profile, update_profile,
)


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

    def test_lowercase_keys_are_canonical_and_required_key_cannot_be_removed(self):
        source = (VALID.replace(b"Address =", b"address =").replace(b"DNS =", b"dns =")
                  .replace(b"PublicKey =", b"publickey =").replace(b"AllowedIPs =", b"allowedips ="))
        profile = parse_profile(source)
        self.assertEqual("10.1.0.2/24", profile.interface["Address"])
        self.assertEqual(parse_profile(VALID).peers[0]["PublicKey"], profile.peers[0]["PublicKey"])
        output = update_profile(profile, dict(profile.interface), [dict(peer) for peer in profile.peers])
        reparsed = parse_profile(output)
        self.assertEqual(profile.interface, reparsed.interface)
        self.assertEqual(profile.peers, reparsed.peers)
        self.assertEqual(profile.hidden_secrets, reparsed.hidden_secrets)
        self.assertIn(b"X-LocalMode = keep-this-value", output)
        with self.assertRaises(ProfileError):
            update_profile(profile, {}, [{"PublicKey": ""}])

    def test_control_characters_cannot_be_normalized_away(self):
        profile = parse_profile(VALID)
        for char in ("\n", "\r", "\x00", "\t", "\x7f", "\x85", "\u2028", "\u2029"):
            with self.subTest(char=ord(char)), self.assertRaises(ProfileError):
                update_profile(profile, {"Table": "off" + char}, [dict(profile.peers[0])])
            with self.subTest(raw_char=ord(char)), self.assertRaises(ProfileError):
                parse_profile(VALID.replace(b"Table = off\n", ("Table = off" + char + "bad\n").encode()))
        self.assertEqual(parse_profile(VALID.replace(b"\n", b"\r\n")).interface, profile.interface)

    def test_export_validates_final_parser_limits(self):
        source = VALID + b"# filler\n" * (512 - len(VALID.splitlines()))
        parsed = parse_profile(source)
        self.assertEqual(512, len(parsed.lines))
        with self.assertRaises(ProfileError):
            update_profile(parsed, {"MTU": "1420"}, [dict(parsed.peers[0])])

    @unittest.skipUnless(os.name == "posix", "requires POSIX directory symlinks")
    def test_draft_directory_symlink_is_never_chmodded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "external"
            external.mkdir(mode=0o755)
            drafts = root / "drafts"
            drafts.symlink_to(external, target_is_directory=True)
            with patch("app.wireguard_profile.os.chmod") as chmod, self.assertRaises(ProfileError):
                DraftStore(drafts).create(12, VALID)
            chmod.assert_not_called()
            self.assertEqual([], list(external.iterdir()))

    def test_draft_record_cap_and_corrupt_types(self):
        with tempfile.TemporaryDirectory() as directory:
            now = [1000.0]
            store = DraftStore(Path(directory) / "drafts", clock=lambda: now[0])
            draft_id = store.create(1, VALID)
            path = store.directory / f"{draft_id}.json"
            normal = {"owner": 1, "created": 1000.0, "payload": VALID.decode()}
            invalid = [b"x" * (MAX_DRAFT_RECORD_BYTES + 1), b"[]", b"{",
                       *(json.dumps({**normal, "owner": value}).encode() for value in (True, "1")),
                       *(json.dumps({**normal, "created": value}).encode()
                         for value in (float("nan"), float("inf"), 10 ** 400, 1001, "1000")),
                       *(json.dumps({**normal, "payload": value}).encode()
                         for value in ([], "x" * (MAX_PROFILE_BYTES + 1)))]
            for index, content in enumerate(invalid):
                path.write_bytes(content)
                for operation in (store.read, store.delete):
                    with self.subTest(case=index, operation=operation.__name__), self.assertRaises(ProfileError):
                        operation(draft_id, 1)
                self.assertTrue(path.is_file())
            path.write_bytes(json.dumps(normal).encode())
            self.assertEqual(VALID, store.read(draft_id, 1))
            now[0] += DRAFT_TTL_SECONDS
            with self.assertRaises(ProfileError):
                store.read(draft_id, 1)

    @unittest.skipUnless(os.name == "posix", "requires POSIX symlink and FIFO")
    def test_draft_purge_does_not_follow_symlink_or_open_fifo(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            drafts = root / "drafts"
            drafts.mkdir()
            (drafts / ("a" * 32 + ".json")).symlink_to(root / "absent.json")
            fifo = drafts / ("b" * 32 + ".json")
            os.mkfifo(fifo)
            store = DraftStore(drafts)
            draft_id = store.create(12, VALID)
            self.assertEqual(VALID, store.read(draft_id, 12))
            with patch("app.wireguard_profile.os.open") as opened, self.assertRaises(ProfileError):
                store.read("b" * 32, 12)
            opened.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "requires POSIX inode replacement")
    def test_opened_draft_inode_and_fd_cleanup_are_checked(self):
        with tempfile.TemporaryDirectory() as directory:
            store = DraftStore(Path(directory) / "drafts")
            draft_id = store.create(12, VALID)
            path = store.directory / f"{draft_id}.json"
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(path.read_bytes())
            original_open = os.open

            def substitute(target, flags, *args, **kwargs):
                os.replace(replacement, path)
                return original_open(target, flags, *args, **kwargs)

            with patch("app.wireguard_profile.os.open", side_effect=substitute), patch(
                "app.wireguard_profile.os.fdopen",
            ) as fdopen, self.assertRaises(ProfileError):
                store.read(draft_id, 12)
            fdopen.assert_not_called()
            opened = []

            def track(target, flags, *args, **kwargs):
                descriptor = original_open(target, flags, *args, **kwargs)
                opened.append(descriptor)
                return descriptor

            with patch("app.wireguard_profile.os.open", side_effect=track), patch(
                "app.wireguard_profile.os.fdopen", side_effect=OSError("synthetic read failure"),
            ), self.assertRaises(ProfileError):
                store.read(draft_id, 12)
            self.assertEqual(1, len(opened))
            with self.assertRaises(OSError):
                os.fstat(opened[0])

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
        with self.admin.session_transaction() as state:
            state["simpleoffice_language"] = "en"
        denied = self.user.post(path, data={"_csrf_token": "u" * 40,
                                          "profile": (BytesIO(VALID), "home.conf")},
                                content_type="multipart/form-data")
        missing_csrf = self.admin.post(path, data={"profile": (BytesIO(VALID), "home.conf")},
                                       content_type="multipart/form-data")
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

    def test_preview_export_envelopes_fail_before_draft_or_parser(self):
        prefix = "/admin/mini-services/wireguard-profiles"
        token = {"X-CSRF-Token": "a" * 40}
        with patch("app.wireguard_profiles_admin._drafts") as drafts, patch(
            "app.wireguard_profiles_admin.parse_profile",
        ) as parse:
            for path, data, mime, status in (
                ("/preview", b"x", "application/json", 415),
                ("/export", b"x", "multipart/form-data; boundary=x", 415),
                ("/export", b"draft_id=" + b"x" * (256 * 1024), "application/x-www-form-urlencoded", 413),
            ):
                with self.subTest(path=path, status=status):
                    response = self.admin.post(prefix + path, data=data, headers=token, content_type=mime)
                    self.assertEqual(status, response.status_code)
                    self.assertIn("no-store", response.headers.get("Cache-Control", ""))
                    self.assertEqual("nosniff", response.headers.get("X-Content-Type-Options"))
            drafts.assert_not_called()
            parse.assert_not_called()

    def test_missing_and_duplicate_uploads_are_rejected_without_storage(self):
        from werkzeug.datastructures import MultiDict

        prefix = "/admin/mini-services/wireguard-profiles/preview"
        token = {"X-CSRF-Token": "a" * 40}
        with patch("app.wireguard_profiles_admin._drafts") as drafts:
            for data in (
                MultiDict([("_csrf_token", "a" * 40)]),
                MultiDict([("_csrf_token", "a" * 40), ("profile", (BytesIO(VALID), "one.conf")),
                           ("profile", (BytesIO(VALID), "two.conf"))]),
            ):
                response = self.admin.post(prefix, data=data, headers=token, content_type="multipart/form-data")
                self.assertEqual(400, response.status_code)
                self.assertIn("no-store", response.headers["Cache-Control"])
            drafts.assert_not_called()

    def test_localized_errors_and_hook_export_never_reflect_submitted_values(self):
        prefix = "/admin/mini-services/wireguard-profiles"
        token = {"X-CSRF-Token": "a" * 40}
        form_token = {"_csrf_token": "a" * 40}
        real = DraftStore(self.root / "localized-drafts")
        private = "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg="
        with patch("app.wireguard_profiles_admin._drafts", return_value=real):
            for lang, extension, invalid, hook in (
                ("de", "Wähle eine .conf-Datei.", "Das Profil ist ungültig",
                 "Entferne Befehlshooks außerhalb dieses Editors vor dem Export."),
                ("en", "Choose a .conf file.", "The profile is invalid",
                 "Remove command hooks outside this editor before export."),
            ):
                with self.admin.session_transaction() as state:
                    state["simpleoffice_language"] = lang
                for filename, payload, expected in (("raw-filename.txt", VALID, extension),
                                                     ("raw-filename.conf", b"invalid", invalid)):
                    response = self.admin.post(prefix + "/preview", headers=token, content_type="multipart/form-data",
                                               data={**form_token, "profile": (BytesIO(payload), filename)})
                    self.assertEqual(400, response.status_code)
                    body = response.get_data(as_text=True)
                    self.assertIn(expected, body)
                    self.assertNotIn("raw-filename", body)
                    self.assertNotIn(private, body)
                    self.assertIn("no-store", response.headers["Cache-Control"])
                    self.assertEqual("nosniff", response.headers["X-Content-Type-Options"])
                hooked = VALID.replace(b"Table = off\n", b"Table = off\nPostUp = raw-hook-sentinel\n")
                with self.admin.session_transaction() as state:
                    owner = int(state["user_id"]) if "user_id" in state else None
                if owner is None:
                    with app.app_context():
                        owner = int(db.get_db().execute("SELECT id FROM user WHERE username='wg-admin'").fetchone()[0])
                draft_id = real.create(owner, hooked)
                response = self.admin.post(prefix + "/export", headers=token,
                                           data={**form_token, "draft_id": draft_id,
                                                 "interface_Address": "raw-secret-sentinel"})
                self.assertEqual(200, response.status_code)
                body = response.get_data(as_text=True)
                self.assertIn(hook, body)
                for sentinel in (private, "raw-hook-sentinel", "raw-secret-sentinel", "keep-this-value"):
                    self.assertNotIn(sentinel, body)
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assertEqual("nosniff", response.headers["X-Content-Type-Options"])
                self.assertEqual(hooked, real.read(draft_id, owner))
                editable = real.create(owner, VALID)
                response = self.admin.post(prefix + "/export", headers=token,
                                           data={**form_token, "draft_id": editable,
                                                 "peer_0_PublicKey": ""})
                self.assertEqual(400, response.status_code)
                self.assertIn("The edited profile contains invalid values" if lang == "en"
                              else "Das bearbeitete Profil enthält ungültige Werte",
                              response.get_data(as_text=True))
                self.assertEqual(VALID, real.read(editable, owner))
                with patch.object(real, "create", side_effect=OSError("raw-secret-sentinel")):
                    response = self.admin.post(prefix + "/preview", headers=token, content_type="multipart/form-data",
                                               data={**form_token, "profile": (BytesIO(VALID), "home.conf")})
                self.assertEqual(503, response.status_code)
                body = response.get_data(as_text=True)
                self.assertIn("Temporary server storage is unavailable" if lang == "en"
                              else "Der temporäre Serverspeicher ist nicht verfügbar", body)
                self.assertNotIn("raw-secret-sentinel", body)
                self.assertIn("no-store", response.headers["Cache-Control"])

    def test_owner_export_requires_valid_required_key_and_consumes_only_own_draft(self):
        prefix = "/admin/mini-services/wireguard-profiles"
        token = {"X-CSRF-Token": "a" * 40}
        data_token = {"_csrf_token": "a" * 40}
        real = DraftStore(self.root / "owner-drafts")
        with app.app_context():
            own = int(db.get_db().execute("SELECT id FROM user WHERE username='wg-admin'").fetchone()[0])
            foreign = int(db.get_db().execute("SELECT id FROM user WHERE username='wg-user'").fetchone()[0])
        mine = real.create(own, VALID)
        other = real.create(foreign, VALID)
        with patch("app.wireguard_profiles_admin._drafts", return_value=real):
            for draft_id, extra in ((other, {}), (mine, {"peer_0_PublicKey": ""}),
                                    (mine, {"private_key": "raw-secret-sentinel"})):
                response = self.admin.post(prefix + "/export", headers=token,
                                           data={**data_token, "draft_id": draft_id, **extra})
                self.assertEqual(400, response.status_code)
                self.assertNotIn("raw-secret-sentinel", response.get_data(as_text=True))
                self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertEqual(VALID, real.read(other, foreign))
            self.assertEqual(VALID, real.read(mine, own))
            response = self.admin.post(prefix + "/export", headers=token,
                                       data={**data_token, "draft_id": mine})
            self.assertEqual(200, response.status_code)
            self.assertIn("attachment", response.headers["Content-Disposition"])
            self.assertEqual(parse_profile(response.data).interface, parse_profile(VALID).interface)
            response.close()
            replay = self.admin.post(prefix + "/export", headers=token,
                                     data={**data_token, "draft_id": mine})
            self.assertEqual(400, replay.status_code)
            self.assertEqual(VALID, real.read(other, foreign))

    @unittest.skipUnless(os.environ.get("SIMPLEOFFICE_WIREGUARD_PROFILE_BROWSER") == "1",
                         "Run through the named WireGuard profile Chromium acceptance")
    def test_mobile_and_desktop_profile_preview_redacts_keys_and_downloads(self):
        from playwright.sync_api import expect, sync_playwright

        server = make_server("127.0.0.1", 0, app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}"
        private_value = "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg="
        public_value = parse_profile(VALID).peers[0]["PublicKey"]
        source = (VALID.replace(b"Address =", b"address =").replace(b"DNS =", b"dns =")
                  .replace(b"PublicKey =", b"publickey =").replace(b"AllowedIPs =", b"allowedips ="))
        with patch("app.wireguard_profiles_admin._drafts", return_value=DraftStore(self.root / "browser-drafts")):
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    try:
                        for lang, heading, review, download, invalid in (
                            ("de", "WireGuard-Profil bearbeiten", "Profil prüfen", "Neue Profildatei herunterladen",
                             "Das Profil ist ungültig"),
                            ("en", "WireGuard profile editor", "Review profile", "Download new profile",
                             "The profile is invalid"),
                        ):
                            with self.admin.session_transaction() as state:
                                state["simpleoffice_language"] = lang
                            cookie = self.admin.get_cookie(app.config.get("SESSION_COOKIE_NAME", "session"))
                            self.assertIsNotNone(cookie)
                            for width in (390, 1280):
                                with self.subTest(lang=lang, width=width), browser.new_context(
                                    viewport={"width": width, "height": 850}, service_workers="block",
                                ) as context:
                                    context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": origin}])
                                    page = context.new_page()
                                    page.route("**/*", lambda route: route.continue_()
                                               if route.request.url.startswith(origin + "/") else route.abort())
                                    page.goto(origin + "/admin/mini-services/wireguard-profiles")
                                    upload = page.locator("#wireguard-profile")
                                    upload.set_input_files({"name": "bad.conf", "mimeType": "text/plain", "buffer": b"invalid"})
                                    upload.focus()
                                    page.keyboard.press("Tab")
                                    expect(page.get_by_role("button", name=review, exact=True)).to_be_focused()
                                    page.keyboard.press("Enter")
                                    expect(page.get_by_role("alert")).to_contain_text(invalid)
                                    upload = page.locator("#wireguard-profile")
                                    upload.set_input_files({"name": "client.conf", "mimeType": "text/plain", "buffer": source})
                                    page.get_by_role("button", name=review, exact=True).focus()
                                    page.keyboard.press("Enter")
                                    expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
                                    expect(page.locator("#interface-Address")).to_have_value("10.1.0.2/24")
                                    expect(page.locator("#peer-0-PublicKey")).to_have_value(public_value)
                                    expect(page.locator("#wireguard-runtime-limits")).to_be_visible()
                                    for value in (private_value, "keep-this-value"):
                                        expect(page.locator("body")).not_to_contain_text(value)
                                        self.assertNotIn(value, page.content())
                                    page.locator("#interface-Address").fill("10.1.0.9/24")
                                    # A label's dynamic help precedes the following input.
                                    dns = page.locator("#interface-DNS")
                                    expect(dns).to_have_attribute("data-so-help-ready", "1")
                                    dns_help = page.locator('label[for="interface-DNS"] .so-field-help[role="button"][tabindex="0"]')
                                    expect(dns_help).to_be_visible()
                                    page.locator("#interface-Address").focus()
                                    page.keyboard.press("Tab")
                                    expect(dns_help).to_be_focused()
                                    page.keyboard.press("Tab")
                                    expect(dns).to_be_focused()
                                    # Keep the natural keyboard path through every remaining field.
                                    for field_id in ("interface-MTU", "interface-Table", "peer-0-PublicKey",
                                                     "peer-0-AllowedIPs", "peer-0-Endpoint", "peer-0-PersistentKeepalive"):
                                        field = page.locator("#" + field_id)
                                        expect(field).to_have_attribute("data-so-help-ready", "1")
                                        help_button = page.locator(f'label[for="{field_id}"] .so-field-help[role="button"][tabindex="0"]')
                                        page.keyboard.press("Tab")
                                        expect(help_button).to_be_focused()
                                        page.keyboard.press("Tab")
                                        expect(field).to_be_focused()
                                    page.keyboard.press("Tab")
                                    expect(page.get_by_role("button", name=download, exact=True)).to_be_focused()
                                    expect(page.locator("#wireguard-other-profile")).to_be_visible()
                                    with page.expect_download() as downloaded:
                                        page.keyboard.press("Enter")
                                    exported = Path(downloaded.value.path()).read_bytes()
                                    parsed = parse_profile(exported)
                                    self.assertEqual("10.1.0.9/24", parsed.interface["Address"])
                                    self.assertEqual("10.1.0.1", parsed.interface["DNS"])
                                    self.assertEqual(public_value, parsed.peers[0]["PublicKey"])
                                    self.assertEqual(parse_profile(VALID).peers[0]["AllowedIPs"], parsed.peers[0]["AllowedIPs"])
                                    self.assertIn(("PrivateKey = " + private_value).encode(), exported)
                                    self.assertIn(("PresharedKey = " + private_value).encode(), exported)
                                    self.assertIn(b"X-LocalMode = keep-this-value", exported)
                    finally:
                        browser.close()
            finally:
                server.shutdown()
                thread.join(timeout=5)
                server.server_close()

from __future__ import annotations

import json
import socket
import ssl
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock, patch
from flask import Flask, g, get_flashed_messages
from werkzeug.exceptions import Forbidden, ServiceUnavailable

from app.fritzbox_contacts import (
    FritzBoxSecretBox,
    FritzBoxStore,
    _as_bool,
    _contact_numbers,
    _is_local_host,
    _NoRedirectHandler,
    FritzBoxClient,
    FritzBoxError,
    _safe_base_url,
    bp,
    discover,
    index,
    sync,
    contact_entry_xml,
)
from app.fritzbox_certificate_routes import trust_certificate


class FritzBoxContactTests(unittest.TestCase):
    def test_local_http_and_https_urls_are_supported(self):
        self.assertEqual(_safe_base_url("http://fritz.box:49000/"), "http://fritz.box:49000")
        self.assertEqual(_safe_base_url("https://fritz.box:49443/"), "https://fritz.box:49443")
        self.assertEqual(_safe_base_url("https://router.example:10443"), "https://router.example:10443")
        self.assertEqual(_safe_base_url("http://192.168.178.1:49000"), "http://192.168.178.1:49000")
        with self.assertRaises(ValueError):
            _safe_base_url("http://example.com:49000")
        with self.assertRaisesRegex(ValueError, "nur mit HTTPS"):
            _safe_base_url("http://192.168.178.1:10443")
        with self.assertRaises(ValueError):
            _safe_base_url("https://user:secret@fritz.box:49443")
        with self.assertRaises(ValueError):
            _safe_base_url("https://fritz.box:49443/path")

    def test_base_authority_rejects_empty_userinfo(self):
        for url in (
            "https://@router.example:10443",
            "https://:@router.example:10443",
            "https://user@router.example:10443",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                _safe_base_url(url)

    def test_request_authority_rejected_before_dns(self):
        client = object.__new__(FritzBoxClient)
        for base, url in (
            ("https://router.example:10443", "https://@router.example:10443/tr64desc.xml"),
            ("https://router.example:10443", "https://user:secret@router.example:10443/tr64desc.xml"),
            ("https://router.example", "https://router.example:0/tr64desc.xml"),
            ("https://router.example", "https://router.example:65536/tr64desc.xml"),
            ("https://router.example:10443", "https://router.example:443/tr64desc.xml"),
            ("https://router.example:10443", "https://other.example:10443/tr64desc.xml"),
        ):
            client.base_url = base
            with self.subTest(url=url), patch(
                "app.fritzbox_transport.socket.getaddrinfo", side_effect=AssertionError("unexpected DNS")
            ) as dns, patch("app.fritzbox_contacts.urllib.request.build_opener") as opener:
                with self.assertRaises(FritzBoxError):
                    client._read(url)
                dns.assert_not_called()
                opener.assert_not_called()

    def test_valid_authorities(self):
        for url in (
            "https://router.example:10443",
            "https://router.example",
            "https://[fd00::1]:10443",
            "http://fritz.box:49000",
        ):
            with self.subTest(url=url):
                self.assertEqual(_safe_base_url(url), url)
        client = object.__new__(FritzBoxClient)
        client.base_url = "https://router.example"
        with patch(
            "app.fritzbox_transport.socket.getaddrinfo", side_effect=RuntimeError("DNS reached")
        ) as dns:
            with self.assertRaisesRegex(RuntimeError, "DNS reached"):
                client._read("https://router.example:443/tr64desc.xml")
            dns.assert_called_once_with("router.example", 443, type=socket.SOCK_STREAM)

    def test_https_custom_nat_port_is_pinned_to_the_resolved_router(self):
        client = object.__new__(FritzBoxClient)
        client.base_url = _safe_base_url("https://router.example:10443")
        client.timeout = 2
        client._password_manager = None
        client._tls_context = ssl.create_default_context()
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"router-response"
        opener = MagicMock()
        opener.open.return_value = response
        with patch("app.fritzbox_transport.socket.getaddrinfo", return_value=[
            (2, 1, 6, "", ("1.1.1.1", 10443)),
        ]), patch("app.fritzbox_contacts.urllib.request.build_opener", return_value=opener) as build_opener:
            self.assertEqual(client._read("https://router.example:10443/tr64desc.xml"), b"router-response")
        pinned = next(handler for handler in build_opener.call_args.args if hasattr(handler, "connect_host"))
        self.assertEqual(pinned.port, 10443)
        self.assertEqual(pinned.connect_host, "1.1.1.1")
        self.assertEqual(pinned._context.verify_mode, ssl.CERT_REQUIRED)

    def test_router_requests_never_follow_redirects(self):
        handler = _NoRedirectHandler()
        self.assertIsNone(handler.redirect_request(None, None, 302, "Found", {}, "https://attacker.invalid"))

    def test_request_pins_the_resolved_private_router_address(self):
        client = object.__new__(FritzBoxClient)
        client.base_url = "http://router.example:49000"
        client.timeout = 2
        client._password_manager = None
        client._tls_context = None
        response = MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = b"router-response"
        opener = MagicMock()
        opener.open.return_value = response
        with patch("app.fritzbox_transport.socket.getaddrinfo", return_value=[
            (2, 1, 6, "", ("192.168.1.20", 49000)),
        ]), patch("app.fritzbox_contacts.urllib.request.build_opener", return_value=opener) as build_opener:
            self.assertEqual(client._read("http://router.example:49000/tr64desc.xml"), b"router-response")
        handlers = build_opener.call_args.args
        pinned = next(handler for handler in handlers if hasattr(handler, "connect_host"))
        self.assertEqual(pinned.connect_host, "192.168.1.20")

    def test_request_rejects_loopback_dns_rebinding_target(self):
        client = object.__new__(FritzBoxClient)
        client.base_url = "https://router.example:49443"
        client.timeout = 2
        with patch("app.fritzbox_transport.socket.getaddrinfo", return_value=[
            (2, 1, 6, "", ("127.0.0.1", 49443)),
        ]), patch("app.fritzbox_contacts.urllib.request.build_opener") as build_opener:
            with self.assertRaisesRegex(Exception, "gesperrtes Netzwerkziel"):
                client._read("https://router.example:49443/tr64desc.xml")
        build_opener.assert_not_called()

    def test_non_admin_cannot_configure_or_probe_router(self):
        flask_app = Flask(__name__)
        with flask_app.test_request_context("/contacts/fritzbox/discover", method="POST"):
            g.user = {"is_admin": False, "is_disabled": False}
            with self.assertRaises(Forbidden):
                discover.__wrapped__()
        with flask_app.test_request_context("/contacts/fritzbox/trust-certificate", method="POST"):
            g.user = {"is_admin": False, "is_disabled": False}
            with self.assertRaises(Forbidden):
                trust_certificate.__wrapped__()

    def test_certificate_trust_requires_password_before_probing_or_loading_settings(self):
        flask_app = Flask(__name__)
        with flask_app.test_request_context("/contacts/fritzbox/trust-certificate", method="POST",
                                           data={"username": "fixture"}):
            g.user = {"username": "owner", "is_admin": True, "is_disabled": False}
            with patch("app.fritzbox_certificate_routes.probe_router_certificate") as probe, \
                    patch("app.fritzbox_certificate_routes._store") as store, \
                    patch("app.fritzbox_certificate_routes.flash") as flash_message, \
                    patch("app.fritzbox_certificate_routes.url_for", return_value="/contacts/fritzbox"):
                self.assertEqual(302, trust_certificate.__wrapped__().status_code)
            probe.assert_not_called()
            store.assert_not_called()
            self.assertIn("erneut eingeben", flash_message.call_args.args[0])

    def test_local_host_detection(self):
        self.assertTrue(_is_local_host("fritz.box"))
        self.assertTrue(_is_local_host("192.168.178.1"))
        self.assertTrue(_is_local_host("fd00::1"))
        self.assertFalse(_is_local_host("example.com"))
        self.assertFalse(_is_local_host("8.8.8.8"))

    def test_boolean_parser(self):
        self.assertIs(_as_bool("1"), True)
        self.assertIs(_as_bool("false"), False)
        self.assertIsNone(_as_bool("unknown"))

    def test_secret_box_roundtrip_is_not_plaintext(self):
        box = FritzBoxSecretBox(b"installation-key-long-enough-for-tests")
        encrypted = box.encrypt("very-secret-password")
        self.assertTrue(encrypted.startswith("enc:v1:"))
        self.assertNotIn("very-secret-password", encrypted)
        self.assertEqual(box.decrypt(encrypted), "very-secret-password")

    def test_contact_xml_maps_name_three_unique_numbers_and_email(self):
        contact = {
            "contact_id": "c1",
            "fields": {
                "display_name": "Ada Lovelace",
                "mobile": "+49 170 123",
                "phone_private": "0203 1234",
                "phone_business": "0203 5678",
                "phone": "+49 170 123",
                "email": "ada@example.test",
            },
        }
        numbers = _contact_numbers(contact)
        self.assertEqual(len(numbers), 3)
        xml = contact_entry_xml(contact, 42)
        root = ET.fromstring(xml)
        self.assertEqual(root.findtext("uniqueid"), "42")
        self.assertEqual(root.findtext("person/realName"), "Ada Lovelace")
        nodes = root.findall("telephony/number")
        self.assertEqual([node.get("type") for node in nodes], ["mobile", "home", "work"])
        self.assertEqual(root.findtext("services/email"), "ada@example.test")

    def test_contact_without_phone_is_not_syncable(self):
        contact = {"fields": {"display_name": "No Phone", "email": "x@example.test"}}
        self.assertEqual(_contact_numbers(contact), [])
        with self.assertRaises(ValueError):
            contact_entry_xml(contact)

    def test_store_encrypts_saved_password_and_keeps_uid_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(Path(directory), b"installation-key-long-enough-for-tests")
            store.save_config(
                "alice",
                {"url": "http://fritz.box:49000", "username": "alice", "verify_tls": True, "phonebook_id": "0"},
                "secret-password",
                True,
            )
            raw = store.path.read_text(encoding="utf-8")
            self.assertNotIn("secret-password", raw)
            payload = json.loads(raw)
            self.assertTrue(payload["connections"][0]["password"].startswith("enc:v1:"))
            self.assertEqual(store.credentials("alice")["plain_password"], "secret-password")
            store.save_mapping("alice", 0, "contact-1", 17)
            self.assertEqual(store.mapping("alice", 0, "contact-1"), 17)
            self.assertIsNone(store.mapping("alice", 1, "contact-1"))

    def test_certificate_pin_requires_https_before_discovery(self):
        with patch.object(FritzBoxClient, "_discover") as discover:
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                FritzBoxClient("http://fritz.box:49000", "alice", "test-secret", certificate_pin="ab" * 32)
            discover.assert_not_called()
            local = FritzBoxClient("http://fritz.box:49000", "alice", "test-secret")
            self.assertEqual("", local.certificate_pin)
            self.assertEqual(ssl.CERT_REQUIRED, local._tls_context.verify_mode)
            secure = FritzBoxClient("https://fritz.box:49443", "alice", "test-secret", certificate_pin="AB" * 32)
            self.assertEqual("ab" * 32, secure.certificate_pin)
            self.assertEqual(2, discover.call_count)

    def test_store_rejects_http_certificate_pin_before_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            config = {"url": "http://fritz.box:49000", "username": "alice", "phonebook_id": "0"}
            validate = MagicMock()
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                store.save_config("alice", {**config, "certificate_pin": "ab" * 32},
                                  "test-secret", True, validate=validate)
            validate.assert_not_called()
            self.assertFalse(store.path.exists())

            store.save_config("alice", config, "test-secret", True)
            payload = json.loads(store.path.read_text(encoding="utf-8"))
            payload["connections"][0]["certificate_pin"] = "ab" * 32
            store.path.write_text(json.dumps(payload), encoding="utf-8")
            before = store.path.read_bytes()
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                store.save_config("alice", config, "test-secret", True, validate=validate)
            validate.assert_not_called()
            self.assertEqual(before, store.path.read_bytes())

    def test_explicit_certificate_pin_is_committed_only_after_validation_and_scoped_to_target(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(Path(directory), b"installation-key-long-enough-for-tests")
            original = {"url": "https://fritz.box:49443", "username": "alice", "phonebook_id": "0"}
            pin = "ab" * 32
            with self.assertRaisesRegex(ValueError, "vor dem Speichern erneut geprüft"):
                store.save_config("alice", {**original, "certificate_pin": pin}, "secret", True)

            def validate(credentials, _require_phonebooks):
                self.assertEqual(pin, credentials["certificate_pin"])

            saved = store.save_config(
                "alice", {**original, "certificate_pin": pin}, "secret", True, validate=validate,
            )
            self.assertEqual(pin, saved["certificate_pin"])
            self.assertEqual(pin, store.credentials("alice")["certificate_pin"])

            changed = store.save_config(
                "alice", {**original, "url": "https://router.example:49443"},
                "new-secret", True, replace_target=True,
            )
            self.assertEqual("", changed["certificate_pin"])

    def test_corrupt_config_is_never_replaced_by_an_empty_store(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            self.assertEqual(store.config("alice")["connection_id"], "")
            store.control.mkdir(parents=True, exist_ok=True)
            for raw in (
                b"{", b"\xff", b"[]", b"{}", b'{"connections":null}',
                b'{"connections":[null]}',
                b'{"connections":[{"owner":"alice","mappings":[]}]}',
                b'{"connections":[{"owner":"alice"},{"owner":"alice"}]}',
                b'{"connections":[{"owner":"alice","mappings":{"2":{"contact-1":17}}}],"connections":[]}',
                b'{"connections":[{"owner":"alice","mappings":{"2":{"contact-1":17,"contact-1":18}}}]}',
                b'{"connections":[{"owner":"alice","phonebook_id":NaN}]}',
            ):
                with self.subTest(raw=raw):
                    store.path.write_bytes(raw)
                    validate = MagicMock()
                    for operation in (
                        lambda: store.config("alice"),
                        lambda: store.save_config("alice", config, "", False, validate=validate),
                        lambda: store.credentials("alice"),
                        lambda: store.save_mapping("alice", 2, "contact-1", 17),
                        lambda: store.select_phonebook("alice", 2, expected_id="old"),
                    ):
                        with self.assertRaisesRegex(FritzBoxError, "Sicherung"):
                            operation()
                        self.assertEqual(store.path.read_bytes(), raw)
                    validate.assert_not_called()

    def test_invalid_persisted_mapping_uid_blocks_reads_and_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            store.control.mkdir(parents=True, exist_ok=True)
            for value in (None, True, False, -1, 1.5, [], {}, "", "bad", "-1", "²", "١", "9" * 5000):
                with self.subTest(value=str(value)[:20]):
                    data = {"version": 1, "connections": [
                        {"owner": "alice", "id": "old", "mappings": {"2:contact-1": value}},
                    ]}
                    store.path.write_text(json.dumps(data), encoding="utf-8")
                    before = store.path.read_bytes()
                    with self.assertRaisesRegex(FritzBoxError, "Sicherung"):
                        store.config("alice")
                    with self.assertRaisesRegex(FritzBoxError, "Sicherung"):
                        store.mapping("alice", 2, "contact-1")
                    with self.assertRaisesRegex(FritzBoxError, "Sicherung"):
                        store.save_mapping("alice", 2, "contact-2", 17)
                    self.assertEqual(store.path.read_bytes(), before)

    def test_valid_mapping_uid_and_missing_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            store.control.mkdir(parents=True, exist_ok=True)
            for value, expected in ((0, 0), (17, 17), ("0017", 17)):
                with self.subTest(value=value):
                    data = {"version": 1, "connections": [
                        {"owner": "alice", "id": "old", "mappings": {"2:contact-1": value}},
                    ]}
                    store.path.write_text(json.dumps(data), encoding="utf-8")
                    self.assertEqual(store.mapping("alice", 2, "contact-1"), expected)
                    self.assertIsNone(store.mapping("alice", 2, "missing"))

    def test_invalid_new_mapping_uid_does_not_write(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            store.control.mkdir(parents=True, exist_ok=True)
            data = {"version": 1, "connections": [
                {"owner": "alice", "id": "old", "mappings": {"2:contact-1": 17}},
            ]}
            store.path.write_text(json.dumps(data), encoding="utf-8")
            before = store.path.read_bytes()
            for value in (True, -1, 1.5, None, "bad"):
                with self.subTest(value=value):
                    with self.assertRaises(ValueError):
                        store.save_mapping("alice", 2, "contact-1", value)
                    self.assertEqual(store.path.read_bytes(), before)
            store.save_mapping("alice", 2, "contact-1", 0)
            self.assertEqual(store.mapping("alice", 2, "contact-1"), 0)

    def test_unreadable_config_does_not_trigger_first_run(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            with patch.object(Path, "read_text", side_effect=PermissionError("private path")):
                with self.assertRaisesRegex(FritzBoxError, "Sicherung") as error:
                    store.config("alice")
                self.assertNotIn("private path", str(error.exception))

    def test_corrupt_config_routes_fail_before_network(self):
        flask_app = Flask(__name__)
        flask_app.secret_key = "synthetic-test-session-key"
        flask_app.register_blueprint(bp)
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            store.control.mkdir(parents=True, exist_ok=True)
            store.path.write_bytes(b"{")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            with patch("app.fritzbox_contacts._store", return_value=store), patch(
                "app.fritzbox_contacts._client"
            ) as client, patch("app.fritzbox_contacts._contacts") as contacts:
                with flask_app.test_request_context("/contacts/fritzbox"):
                    g.user = {"username": "alice", "is_admin": True, "is_disabled": False}
                    with self.assertRaises(ServiceUnavailable):
                        index.__wrapped__()
                for view, path in ((discover, "discover"), (sync, "sync")):
                    with self.subTest(path=path), flask_app.test_request_context(
                        f"/contacts/fritzbox/{path}", method="POST", data=config,
                    ):
                        g.user = {"username": "alice", "is_admin": True, "is_disabled": False}
                        self.assertEqual(view.__wrapped__().status_code, 302)
                        self.assertIn("Sicherung", " ".join(get_flashed_messages()))
                contacts.assert_not_called()
                client.assert_not_called()
                self.assertEqual(store.path.read_bytes(), b"{")

    def test_unreadable_saved_password_requires_reentry_without_erasing_mappings(self):
        with tempfile.TemporaryDirectory() as directory:
            # Produce the on-disk fixture through the real encrypted writer.
            previous = FritzBoxStore(directory, b"previous-installation-key")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            original = previous.save_config("alice", config, "synthetic-password", True)
            previous.save_mapping("alice", 2, "contact-1", 17)
            store = FritzBoxStore(directory, b"current-installation-key")
            before = store.path.read_bytes()
            encrypted_value = json.loads(before)["connections"][0]["password"]
            self.assertTrue(encrypted_value.startswith("enc:v1:"))
            self.assertNotIn(b"synthetic-password", before)

            def assert_reentry_without_write(unreadable_value):
                with self.assertRaisesRegex(FritzBoxError, "Passwort nicht lesbar") as error:
                    store.credentials("alice", expected_id=original["connection_id"])
                self.assertNotIn(unreadable_value, str(error.exception))
                self.assertEqual(store.path.read_bytes(), before)
                credentials = store.credentials("alice", "replacement", expected_id=original["connection_id"])
                self.assertEqual(credentials["plain_password"], "replacement")
                self.assertEqual(store.path.read_bytes(), before)

            assert_reentry_without_write(encrypted_value)
            # Exercise invalid encodings through the JSON reader, but do not
            # write a password field outside the production encryption path.
            for case, marker in (
                ("invalid-alphabet", "enc:v1:!"),
                ("wrong-format", "bad-format"),
                ("non-ascii", "enc:v1:ä"),
                ("invalid-length", "enc:v1:a"),
            ):
                with self.subTest(case=case):
                    payload = json.loads(before)
                    payload["connections"][0]["password"] = marker
                    with patch.object(Path, "read_text", return_value=json.dumps(payload)) as read:
                        assert_reentry_without_write(marker)
                        self.assertEqual(read.call_count, 2)
            repaired = store.save_config("alice", config, "replacement", True)
            self.assertEqual(repaired["connection_id"], original["connection_id"])
            self.assertEqual(store.credentials("alice")["plain_password"], "replacement")
            self.assertEqual(store.mapping("alice", 2, "contact-1"), 17)

    def test_unreadable_saved_password_aborts_discover_and_sync_before_network(self):
        flask_app = Flask(__name__)
        flask_app.secret_key = "synthetic-test-session-key"
        flask_app.register_blueprint(bp)
        with tempfile.TemporaryDirectory() as directory:
            previous = FritzBoxStore(directory, b"previous-installation-key")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            original = previous.save_config("alice", config, "synthetic-password", True)
            previous.save_mapping("alice", 2, "contact-1", 17)
            store = FritzBoxStore(directory, b"current-installation-key")
            before = json.loads(store.path.read_text(encoding="utf-8"))["connections"][0]
            for view, path in ((discover, "discover"), (sync, "sync")):
                with self.subTest(path=path), flask_app.test_request_context(
                    f"/contacts/fritzbox/{path}", method="POST",
                    data={**config, "connection_id": original["connection_id"], "contact_id": "contact-1"},
                ):
                    g.user = {"username": "alice", "is_admin": True, "is_disabled": False}
                    with patch("app.fritzbox_contacts._store", return_value=store), patch(
                        "app.fritzbox_contacts._client"
                    ) as client:
                        result = view.__wrapped__()
                    self.assertEqual(result.status_code, 302)
                    self.assertIn("Passwort nicht lesbar", " ".join(get_flashed_messages()))
                    client.assert_not_called()
            after = json.loads(store.path.read_text(encoding="utf-8"))["connections"][0]
            for key in ("id", "password", "mappings"):
                self.assertEqual(after[key], before[key])

    def test_target_change_requires_new_password_and_mapping_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            original = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            old = store.save_config("alice", original, "old-test-password", True)
            store.save_mapping("alice", 2, "contact-1", 17)
            before = store.path.read_bytes()
            for changed in (
                {**original, "url": "https://router.example:20443"},
                {**original, "url": "https://other.example:10443"},
                {**original, "username": "other"},
            ):
                with self.subTest(changed=changed):
                    with self.assertRaisesRegex(ValueError, "Passwort neu eingeben"):
                        store.save_config("alice", changed, "", True, replace_target=True)
                    with self.assertRaisesRegex(ValueError, "Zielwechsel bitte bestätigen"):
                        store.save_config("alice", changed, "new-test-password", True)
                    self.assertEqual(store.path.read_bytes(), before)
            new = store.save_config("alice", {**original, "url": "https://router.example:20443"},
                                    "new-test-password", False, replace_target=True)
            self.assertNotEqual(old["connection_id"], new["connection_id"])
            self.assertFalse(new["password_saved"])
            self.assertEqual(new["phonebook_id"], "")
            self.assertIsNone(store.mapping("alice", 2, "contact-1"))
            with self.assertRaisesRegex(ValueError, "Passwort ist erforderlich"):
                store.credentials("alice")
            self.assertEqual(store.credentials("alice", "new-test-password")["plain_password"], "new-test-password")
            before = store.path.read_bytes()
            with self.assertRaisesRegex(ValueError, "Verbindung wurde geändert"):
                store.credentials("alice", "old-test-password", expected_id=old["connection_id"])
            with self.assertRaisesRegex(ValueError, "Verbindung wurde geändert"):
                store.mapping("alice", 2, "contact-1", expected_id=old["connection_id"])
            with self.assertRaisesRegex(ValueError, "Verbindung wurde geändert"):
                store.save_mapping("alice", 2, "contact-1", 17, expected_id=old["connection_id"])
            with self.assertRaisesRegex(ValueError, "Verbindung wurde geändert"):
                store.select_phonebook("alice", 2, expected_id=old["connection_id"])
            self.assertEqual(store.path.read_bytes(), before)

    def test_router_replacement_keeps_working_configuration_on_failed_verification(self):
        flask_app = Flask(__name__)
        flask_app.secret_key = "synthetic-test-session-key"
        flask_app.register_blueprint(bp)
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            old = store.save_config("alice", config, "old-test-password", True)
            store.save_mapping("alice", 2, "contact-1", 17)
            before = store.path.read_bytes()
            new = {**config, "url": "https://router.example:20443"}
            with flask_app.test_request_context(
                "/contacts/fritzbox/discover", method="POST",
                data={**new, "password": "new-test-password", "remember": "1", "replace_target": "1"},
            ):
                g.user = {"username": "alice", "is_admin": True, "is_disabled": False}
                with patch("app.fritzbox_contacts._store", return_value=store), patch(
                    "app.fritzbox_contacts._client"
                ) as client:
                    client.return_value.status.return_value = {"errors": []}
                    client.return_value.phonebooks.side_effect = FritzBoxError("Telefonbuch nicht erreichbar")
                    result = discover.__wrapped__()
                    self.assertEqual(result.status_code, 302)
                    self.assertIn("Telefonbuch nicht erreichbar", " ".join(get_flashed_messages()))
                self.assertEqual(store.path.read_bytes(), before)
                self.assertEqual(store.credentials("alice", expected_id=old["connection_id"])["plain_password"],
                                 "old-test-password")
                self.assertEqual(store.mapping("alice", 2, "contact-1"), 17)

    def test_verified_router_replacement_commits_only_after_the_check(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            old = store.save_config("alice", config, "old-test-password", True)
            store.save_mapping("alice", 2, "contact-1", 17)
            new_url = "https://router.example:20443"

            def verify(credentials, require_phonebooks):
                self.assertTrue(require_phonebooks)
                self.assertEqual(credentials["url"], new_url)
                self.assertEqual(credentials["plain_password"], "new-test-password")
                self.assertEqual(store.config("alice")["connection_id"], old["connection_id"])

            new = store.save_config("alice", {**config, "url": new_url},
                                    "new-test-password", True, replace_target=True, validate=verify)
            self.assertNotEqual(new["connection_id"], old["connection_id"])
            self.assertIsNone(store.mapping("alice", 2, "contact-1"))
            self.assertEqual(store.credentials("alice")["plain_password"], "new-test-password")

    def test_connection_verification_does_not_overwrite_concurrent_mapping(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            old = store.save_config("alice", config, "old-test-password", True)

            def verify(credentials, new_target):
                self.assertTrue(new_target)
                self.assertEqual(credentials["plain_password"], "new-test-password")
                store.save_mapping("alice", 2, "contact-1", 17, expected_id=old["connection_id"])

            with self.assertRaisesRegex(ValueError, "Verbindung wurde geändert"):
                store.save_config("alice", {**config, "url": "https://router.example:20443"},
                                  "new-test-password", True, replace_target=True, validate=verify)
            self.assertEqual(store.config("alice")["connection_id"], old["connection_id"])
            self.assertEqual(store.mapping("alice", 2, "contact-1"), 17)

    def test_invalid_legacy_target_can_be_repaired_without_reusing_password(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            config = {"url": "https://router.example:10443", "username": "alice", "phonebook_id": 2}
            old = store.save_config("alice", config, "old-test-password", True)
            store.save_mapping("alice", 2, "contact-1", 17)
            payload = json.loads(store.path.read_text(encoding="utf-8"))
            payload["connections"][0]["url"] = "https://@router.example:10443"
            store.path.write_text(json.dumps(payload), encoding="utf-8")
            before = store.path.read_bytes()
            with self.assertRaisesRegex(ValueError, "Passwort neu eingeben"):
                store.save_config("alice", config, "", True, replace_target=True)
            self.assertEqual(store.path.read_bytes(), before)
            repaired = store.save_config("alice", config, "fresh-test-password", True, replace_target=True)
            self.assertNotEqual(old["connection_id"], repaired["connection_id"])
            self.assertEqual(store.credentials("alice")["plain_password"], "fresh-test-password")
            self.assertIsNone(store.mapping("alice", 2, "contact-1"))

    def test_equivalent_https_authority_keeps_credentials_and_mappings(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(directory, b"installation-key-long-enough-for-tests")
            config = {"url": "https://ROUTER.example", "username": "alice", "phonebook_id": 2}
            old = store.save_config("alice", config, "test-password", True)
            store.save_mapping("alice", 2, "contact-1", 17)
            new = store.save_config("alice", {**config, "url": "https://router.example:443/"}, "", True)
            self.assertEqual(old["connection_id"], new["connection_id"])
            self.assertEqual(store.credentials("alice", expected_id=new["connection_id"])["plain_password"], "test-password")
            self.assertEqual(store.mapping("alice", 2, "contact-1", expected_id=new["connection_id"]), 17)
            store.select_phonebook("alice", 3, expected_id=new["connection_id"])
            self.assertEqual(store.config("alice")["phonebook_id"], 3)
            self.assertEqual(store.mapping("alice", 2, "contact-1"), 17)

    def test_old_disabled_tls_local_config_migrates_to_local_tr064_http(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(Path(directory), b"installation-key-long-enough-for-tests")
            store.control.mkdir(parents=True, exist_ok=True)
            store.path.write_text(json.dumps({
                "version": 1,
                "connections": [{
                    "id": "old",
                    "owner": "alice",
                    "url": "https://fritz.box:49443",
                    "username": "alice",
                    "password": store.secrets.encrypt("secret-password"),
                    "verify_tls": False,
                    "phonebook_id": 0,
                    "mappings": {},
                }],
            }), encoding="utf-8")
            self.assertEqual(store.config("alice")["url"], "http://fritz.box:49000")
            self.assertEqual(store.credentials("alice")["url"], "http://fritz.box:49000")
            self.assertTrue(store.credentials("alice")["verify_tls"])

    def test_old_disabled_tls_private_ip_config_migrates_to_local_tr064_http(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(Path(directory), b"installation-key-long-enough-for-tests")
            store.control.mkdir(parents=True, exist_ok=True)
            store.path.write_text(json.dumps({
                "version": 1,
                "connections": [{
                    "id": "old-ip",
                    "owner": "alice",
                    "url": "https://192.168.178.1:49443",
                    "username": "alice",
                    "password": store.secrets.encrypt("secret-password"),
                    "verify_tls": False,
                    "phonebook_id": 0,
                    "mappings": {},
                }],
            }), encoding="utf-8")
            self.assertEqual(store.config("alice")["url"], "http://192.168.178.1:49000")
            self.assertEqual(store.credentials("alice")["url"], "http://192.168.178.1:49000")

    def test_safe_config_never_exposes_password(self):
        with tempfile.TemporaryDirectory() as directory:
            store = FritzBoxStore(Path(directory), b"installation-key-long-enough-for-tests")
            config = store.save_config(
                "alice",
                {"url": "http://fritz.box:49000", "username": "alice", "verify_tls": False, "phonebook_id": "2"},
                "secret-password",
                True,
            )
            self.assertNotIn("password", config)
            self.assertTrue(config["password_saved"])
            self.assertTrue(config["verify_tls"])
            self.assertEqual(config["phonebook_id"], 2)


if __name__ == "__main__":
    unittest.main()

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask, g
from app.mini_services_api import bp as control_bp
from app.network_boot_http import bp as http_bp
from app.network_boot_admin import bp as admin_bp
from app.network_boot_service import status
from app.security_controls import protect_browser_mutation
from simpleoffice_network_boot import assets_root, load_boot_settings, save_boot_settings, list_assets, store_asset


class HttpBootLifecycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "mini.json"
        env = patch.dict(os.environ, {"SIMPLEOFFICE_MINI_SERVICES_CONFIG": str(self.path)})
        env.start(); self.addCleanup(env.stop)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, TEST_CSRF_PROTECTION=True, SECRET_KEY="test-secret")
        for bp in (control_bp, http_bp, admin_bp):
            self.app.register_blueprint(bp)
        self.app.add_url_rule("/login", endpoint="auth.login", view_func=lambda: "Login")
        self.user = {"id": 1, "is_admin": True, "is_disabled": False}
        self.app.before_request(lambda: setattr(g, "user", self.user))
        # Minimal app without the real g.language loader; this suite asserts German strings.
        self.app.before_request(lambda: setattr(g, "language", "de"))
        self.app.before_request(protect_browser_mutation)
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "x" * 40
        self.headers = {"X-CSRF-Token": "x" * 40}
        for target in ("app.mini_services_api.audit", "app.network_boot_admin.audit"):
            mock = patch(target); mock.start(); self.addCleanup(mock.stop)

    def action(self, name):
        return self.client.post("/api/mini-services/http-boot/" + name, json={}, headers=self.headers)

    def test_menu_and_usb_download_follow_existing_permission_boundaries(self):
        settings = {"http_base_url": "https://boot.example.test", "profiles": [
            {"id": "live", "mode": "iso", "iso": "live.iso", "architectures": [0]},
        ]}
        path = "/admin/mini-services/network-boot/usb-preloader/bios"
        menu_path = "/network-boot/menu?arch=bios"
        save_boot_settings(settings, self.path)
        self.assertEqual(404, self.client.get(menu_path).status_code)
        self.user["is_admin"] = False
        self.assertEqual(403, self.client.get(path).status_code)
        self.user["is_admin"] = True
        response = self.client.get(path)
        self.assertEqual(200, response.status_code)
        self.assertIn("autoexec.ipxe", response.headers["Content-Disposition"])
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertIn("https://boot.example.test/network-boot/menu?arch=bios", response.text)
        self.assertFalse(load_boot_settings(self.path)["enabled"])
        settings["enabled"] = True
        save_boot_settings(settings, self.path)
        store_asset(io.BytesIO(b"ISO fixture"), "live.iso", self.path)
        self.assertEqual(404, self.client.get("/network-boot/menu?arch=unknown").status_code)
        response = self.client.get(menu_path)
        self.assertEqual(200, response.status_code)
        self.assertEqual("no-store", response.headers["Cache-Control"])
        self.assertEqual("text/plain", response.mimetype)
        self.assertTrue(response.text.startswith("#!ipxe\n"))
        self.assertIn("choice?profile=live", response.text)
        choice = next(line.split()[2] for line in response.text.splitlines() if "choice?profile=" in line)
        selected = self.client.get("/network-boot/" + choice)
        self.assertEqual(200, selected.status_code)
        self.assertEqual("text/plain", selected.mimetype)
        self.assertEqual("no-store", selected.headers["Cache-Control"])
        self.assertIn("sanboot https://boot.example.test/network-boot/files/live.iso", selected.text)
        settings["profiles"][0]["enabled"] = False
        save_boot_settings(settings, self.path)
        self.assertEqual(404, self.client.get("/network-boot/" + choice).status_code)

    def test_guided_profile_create_update_delete_preserves_settings_and_assets(self):
        save_boot_settings({"tftp_port": 1069}, self.path)
        store_asset(io.BytesIO(b"kernel"), "kernel", self.path)
        url = "/admin/mini-services/network-boot/profiles"
        form = {"id": "linux", "label": "Linux", "mode": "kernel", "kernel": "kernel", "architectures": "0,7", "enabled": "1", "default": "1"}
        self.assertEqual(403, self.client.post(url, data=form).status_code)
        self.assertEqual(302, self.client.post(url, data=form, headers=self.headers).status_code)
        config = load_boot_settings(self.path)
        self.assertFalse(config["enabled"])
        self.assertEqual(1069, config["tftp_port"])
        self.assertEqual("linux", config["default_profile"])
        self.assertEqual([0, 7], config["profiles"][0]["architectures"])
        self.assertEqual(302, self.client.post(url, data={**form, "original_id": "linux", "id": "rescue"}, headers=self.headers).status_code)
        self.assertEqual("rescue", load_boot_settings(self.path)["default_profile"])
        self.assertEqual(302, self.client.post(url, data={"original_id": "rescue", "action": "delete"}, headers=self.headers).status_code)
        self.assertEqual([], load_boot_settings(self.path)["profiles"])
        self.assertEqual("", load_boot_settings(self.path)["default_profile"])
        self.assertEqual(b"kernel", (assets_root(self.path) / "kernel").read_bytes())

    def test_guided_profile_rejects_invalid_input_and_keeps_form(self):
        save_boot_settings({"profiles": [{"id": "existing", "kernel": "kernel"}]}, self.path)
        before = load_boot_settings(self.path)
        url = "/admin/mini-services/network-boot/profiles"
        for form in ({"id": "existing", "mode": "kernel", "kernel": "other"}, {"id": "new", "mode": "kernel", "kernel": "../../outside"}, {"id": "new", "mode": "chain", "chain_url": "file:///private"}):
            with patch("app.network_boot_admin._page", return_value="invalid") as page:
                self.assertEqual(400, self.client.post(url, data=form, headers=self.headers).status_code)
                self.assertEqual(form["id"], page.call_args.kwargs["profile_form"]["id"])
            self.assertEqual(before, load_boot_settings(self.path))
        self.user["is_admin"] = False
        self.assertEqual(403, self.client.post(url, data={}, headers=self.headers).status_code)

    def test_guided_profile_write_error_is_retryable(self):
        with patch("app.network_boot_admin.save_boot_settings", side_effect=PermissionError("private")), patch("app.network_boot_admin._page", return_value="retry") as page:
            response = self.client.post("/admin/mini-services/network-boot/profiles", data={"id": "new", "mode": "kernel", "kernel": "vmlinuz"}, headers=self.headers)
        self.assertEqual(503, response.status_code)
        self.assertEqual("vmlinuz", page.call_args.kwargs["profile_form"]["kernel"])
        self.assertEqual([], load_boot_settings(self.path)["profiles"])

    def test_status_and_idempotent_lifecycle_without_mini_worker(self):
        self.assertEqual("stopped", self.client.get("/api/mini-services/http-boot").json["state"])
        config = {"default_profile": "linux", "profiles": [{"id": "linux", "kernel": "kernel"}]}
        save_boot_settings(config, self.path)
        store_asset(io.BytesIO(b"kernel"), "kernel", self.path)
        for name in ("start", "start", "restart"):
            response = self.action(name)
            self.assertEqual(200, response.status_code)
            self.assertEqual("running", response.json["state"])
        self.assertTrue(load_boot_settings(self.path)["enabled"])
        for name in ("stop", "stop"):
            self.assertEqual("stopped", self.action(name).json["state"])
        self.assertFalse(load_boot_settings(self.path)["enabled"])
        self.assertEqual(404, self.client.get("/network-boot/files/kernel").status_code)

    def test_missing_profile_and_file_have_useful_health_and_recover(self):
        self.assertEqual("waiting", self.action("start").json["state"])
        save_boot_settings({"enabled": True, "default_profile": "linux", "profiles": [{"id": "linux", "kernel": "kernel"}]}, self.path)
        self.assertEqual("degraded", self.client.get("/api/mini-services/http-boot").json["state"])
        store_asset(io.BytesIO(b"kernel"), "kernel", self.path)
        self.assertEqual("running", self.client.get("/api/mini-services/http-boot").json["state"])
        with self.app.app_context(), patch.dict(self.app.blueprints, {}, clear=True):
            self.assertEqual("unavailable", status()["state"])

    def test_scan_is_metadata_only_and_failure_is_persisted(self):
        store_asset(io.BytesIO(b"kernel"), "kernel", self.path)
        with patch("simpleoffice_network_boot.hashlib.sha256", side_effect=AssertionError("no hashing during scan")):
            response = self.action("scan")
        self.assertEqual(1, response.json["count"])
        with patch("app.network_boot_service.list_assets", side_effect=PermissionError):
            self.assertEqual(400, self.action("scan").status_code)
        row = self.client.get("/api/mini-services/http-boot").json
        self.assertEqual("failed", row["scan"]["state"])

    def test_settings_require_admin_and_csrf_and_retain_invalid_submission(self):
        url = "/admin/mini-services/network-boot/settings"
        body = {"boot_json": json.dumps({"enabled": True})}
        self.assertEqual(403, self.client.post(url, data=body).status_code)
        self.user["is_admin"] = False
        self.assertEqual(403, self.client.post(url, data=body, headers=self.headers).status_code)
        self.assertEqual(403, self.action("start").status_code)
        self.user["is_admin"] = True
        self.assertEqual(302, self.client.post(url, data=body, headers=self.headers).status_code)
        self.assertTrue(load_boot_settings(self.path)["enabled"])
        with patch("app.network_boot_admin._page", return_value="invalid") as page:
            response = self.client.post(url, data={"boot_json": '{"enabled":"false"}'}, headers=self.headers)
            self.assertEqual(400, response.status_code)
            page.assert_called_once_with('{"enabled":"false"}')
        self.assertTrue(load_boot_settings(self.path)["enabled"])
        self.assertEqual(302, self.client.post(url, data={"action": "reset"}, headers=self.headers).status_code)
        self.assertFalse(load_boot_settings(self.path)["enabled"])


class BootAssetAtomicityTests(unittest.TestCase):
    def test_parallel_same_name_writes_have_private_distinct_temporaries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mini.json"

            class InterleavedSource(io.BytesIO):
                def read(self, size=-1):
                    if self.tell() == 0:
                        store_asset(io.BytesIO(b"second"), "kernel", path)
                    return super().read(size)

            store_asset(InterleavedSource(b"first"), "kernel", path)
            target = assets_root(path) / "kernel"
            self.assertEqual(b"first", target.read_bytes())
            self.assertEqual([target], list(assets_root(path).iterdir()))
            if os.name == "posix":
                self.assertEqual(0o600, target.stat().st_mode & 0o777)

    def test_failed_upload_preserves_previous_file_and_scan_skips_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "mini.json"
            store_asset(io.BytesIO(b"old"), "kernel", path)
            with self.assertRaises(ValueError):
                store_asset(io.BytesIO(b"too large"), "kernel", path, max_bytes=1)
            self.assertEqual(b"old", (assets_root(path) / "kernel").read_bytes())
            (assets_root(path) / ".boot-private.part").write_bytes(b"in progress")
            rows = list_assets(path, include_hash=False)
            self.assertEqual(["kernel"], [row["path"] for row in rows])
            self.assertNotIn("sha256", rows[0])


if __name__ == "__main__":
    unittest.main()

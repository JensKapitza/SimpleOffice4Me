import tempfile
import time
import unittest
import os
import sqlite3
import shutil
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

from flask import Flask, g
from app.mini_services_api import bp
from app.security_controls import protect_browser_mutation
from simpleoffice_mini_control import ControlStore
from simpleoffice_mini_core import write_status
from tools.mini_services import Worker


class ControlStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "mini.json"
        self.store = ControlStore(self.path)

    def test_settings_validate_persist_and_cannot_create_services(self):
        for value in ({"enabled": "false", "autostart": True}, {}, None):
            with self.assertRaises(ValueError):
                self.store.save_preferences("sip", value)
        self.store.save_preferences("sip", {"enabled": True, "autostart": False})
        self.assertFalse(ControlStore(self.path).preferences()["sip"]["autostart"])
        with self.assertRaises(ValueError):
            self.store.enqueue("../../outside", "start")

    def test_duplicate_pending_actions_and_stop_start_order(self):
        first = self.store.enqueue("sip", "start")
        self.assertEqual(first["id"], self.store.enqueue("sip", "start")["id"])
        stop = self.store.enqueue("sip", "stop")
        second = self.store.enqueue("sip", "start")
        self.assertNotEqual(first["id"], second["id"])
        for expected in (first, stop, second):
            command = self.store.claim()
            self.assertEqual(expected["id"], command["id"])
            self.store.finish(command["id"], True, {"ok": True})
        self.assertIsNone(self.store.claim())

    def test_queue_is_bounded_and_expired_commands_do_not_run(self):
        for i in range(32):
            self.store.enqueue("sip", "start" if i % 2 else "stop")
        with self.assertRaises(ValueError):
            self.store.enqueue("dns", "start")
        with patch("simpleoffice_mini_control.time.time", return_value=time.time() + 120):
            self.assertIsNone(self.store.claim())

    def test_crash_recovery_marks_unfinished_actions_as_failed(self):
        action = self.store.enqueue("sip", "start")
        self.store.claim()
        self.store.recover_interrupted()
        self.assertEqual("failed", self.store.operation(action["id"])["state"])

    def test_worker_manual_stop_and_start_preserve_autostart_preference(self):
        self.store.save_preferences("sip", {"enabled": True, "autostart": False})
        worker = Worker(self.path)
        with patch("tools.mini_services.SipRegistrarService") as sip:
            worker._load_network_services()
            sip.assert_not_called()
            for action in ("start", "stop", "restart"):
                command = self.store.enqueue("sip", action)
                worker._execute(self.store.claim())
                self.assertEqual("completed", self.store.operation(command["id"])["state"])
            worker.stop()
        self.assertFalse(self.store.preferences()["sip"]["autostart"])


class MiniApiTests(unittest.TestCase):
    def test_android_routes_to_native_audio_and_does_not_queue_dhcp_commands(self):
        with patch.dict(os.environ, {"SIMPLEOFFICE_ANDROID": "1"}), \
                patch("app.mini_services_api.audio_dependencies") as linux_dependencies:
            dhcp = self.client.get("/api/mini-services/dhcp")
            self.assertEqual(200, dhcp.status_code)
            self.assertEqual("server-only", dhcp.json["owner"])
            self.assertEqual([], dhcp.json["capabilities"])
            for action in ("start", "scan", "settings"):
                response = self.client.post(f"/api/mini-services/dhcp/{action}", json={}, headers=self.headers)
                self.assertEqual(409, response.status_code)
                self.assertEqual("server_only", response.json["code"])
            for device in ("audio-sender", "audio-receiver"):
                status = self.client.get(f"/api/mini-services/{device}").json
                self.assertEqual("android-native", status["owner"])
                self.assertNotIn("dependencies", status)
                response = self.client.post(f"/api/mini-services/{device}/start", json={}, headers=self.headers)
                self.assertEqual("android_native_audio", response.json["code"])
            self.assertFalse(any(call.args[0] in {"sender", "receiver"} for call in linux_dependencies.call_args_list))
            self.assertIsNone(ControlStore(self.path).claim())

    def test_sftp_corrupt_config_is_visible_and_can_be_replaced_through_api(self):
        from app.sftp_service import DEFAULTS, settings
        path = self.path.parent / "sftp-service.json"
        path.write_text('{"mode": [], "port": null}', encoding="utf-8")
        with patch("tools.service_control.RUN_DIR", self.path.parent / "run"), \
                patch("tools.service_control.read", return_value=None):
            response = self.client.get("/api/mini-services/sftp")
            self.assertEqual(200, response.status_code)
            self.assertEqual("unavailable", response.json["state"])
            rejected = self.client.post("/api/mini-services/sftp/settings", json={"enabled": True}, headers=self.headers)
            self.assertEqual(400, rejected.status_code)
            candidate = {**DEFAULTS, "port": 2233}
            repaired = self.client.post("/api/mini-services/sftp/settings", json=candidate, headers=self.headers)
            self.assertEqual(200, repaired.status_code)
            self.assertEqual(candidate, settings())

    def test_sftp_api_delegates_settings_and_actions_with_existing_csrf_gate(self):
        with patch("app.sftp_service.save_settings", return_value={"enabled": True}) as save:
            response = self.client.post("/api/mini-services/sftp/settings", json={"enabled": True}, headers=self.headers)
            self.assertEqual(200, response.status_code)
            save.assert_called_once_with({"enabled": True})
        with patch("app.sftp_service.action", return_value={"state": "running"}) as action:
            self.assertEqual(403, self.client.post("/api/mini-services/sftp/start", json={}).status_code)
            action.assert_not_called()
            response = self.client.post("/api/mini-services/sftp/start", json={}, headers=self.headers)
            self.assertEqual(200, response.status_code)
            action.assert_called_once_with("start", "")

    @unittest.skipUnless(shutil.which("node"), "Node.js required for frontend regression tests")
    def test_frontend_scan_states_and_failure_feedback(self):
        script = Path(__file__).resolve().parent / "mini_services_frontend.test.cjs"
        result = subprocess.run([shutil.which("node"), "--test", str(script)], capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_sender_scan_uses_configured_backend_and_safe_configuration_errors(self):
        url = "/api/mini-services/audio-sender/scan"
        for backend in ("pulse", "alsa", "dshow"):
            with self.subTest(backend=backend), patch("app.audio_streamer_config.settings", return_value={"backend": backend}), patch("app.audio_output_discovery.discover_microphone_inputs", return_value=[{"id": "mic", "backend": backend}]) as scan:
                result = self.client.post(url, json={}, headers=self.headers)
                self.assertEqual(200, result.status_code)
                scan.assert_called_once_with(backend)
                self.assertEqual(backend, result.json["targets"][0]["backend"])
        with patch("app.audio_streamer_config.settings", side_effect=ValueError("secret-setting")), patch("app.audio_output_discovery.discover_microphone_inputs") as scan:
            result = self.client.post(url, json={}, headers=self.headers)
        self.assertEqual(503, result.status_code)
        self.assertNotIn("secret-setting", result.get_data(as_text=True))
        self.assertEqual("failed", ControlStore(self.path).scan("audio-sender")["state"])
        scan.assert_not_called()

    def test_audio_scan_publishes_progress_and_records_storage_failure(self):
        store = ControlStore(self.path)
        def discover():
            self.assertEqual("scanning", store.scan("audio-output")["state"])
            return [{"id": "speaker"}]
        with patch("app.audio_output_discovery.discover_speaker_outputs", side_effect=discover), patch("app.audio_output_admin._store") as output_store:
            output_store.return_value.sync_local_outputs.side_effect = sqlite3.OperationalError("secret-db-path")
            result = self.client.post("/api/mini-services/audio-output/scan", json={}, headers=self.headers)
        self.assertEqual(503, result.status_code)
        self.assertNotIn("secret-db-path", result.get_data(as_text=True))
        self.assertEqual("failed", store.scan("audio-output")["state"])

    def test_audio_worker_scan_storage_failure_is_visible_through_admin_api(self):
        from app.audio_output_worker import worker

        worker.stop()
        previous_root = worker.root
        previous_scan = worker.scan_result
        previous_next_scan = worker.next_scan
        self.addCleanup(worker.stop)
        self.addCleanup(setattr, worker, "root", previous_root)
        self.addCleanup(setattr, worker, "scan_result", previous_scan)
        self.addCleanup(setattr, worker, "next_scan", previous_next_scan)
        worker.root = self.temp.name + "/audio"
        worker.scan_result = {"state": "waiting", "count": 0, "updated_at": None}
        worker.next_scan = 0
        store = Mock()
        store.root = Path(worker.root)
        store.service_settings.return_value = {}
        store.claim.return_value = None
        store.sync_local_outputs.side_effect = sqlite3.OperationalError("secret-db-path")
        with patch.object(worker, "store", return_value=store), patch("app.audio_output_admin.audit"), patch(
            "app.audio_output_discovery.discover_speaker_outputs", return_value=[{"id": "speaker"}]
        ):
            started = self.client.post("/api/mini-services/audio-output/start", json={}, headers=self.headers)
            self.assertIn(started.status_code, (200, 409))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                status = self.client.get("/admin/mini-services/audio")
                if status.json.get("service", {}).get("scan", {}).get("state") == "failed":
                    break
                time.sleep(0.02)
            self.assertEqual(200, status.status_code)
            self.assertEqual("failed", status.json["service"]["scan"]["state"])
            self.assertEqual(0, status.json["service"]["scan"]["count"])
            self.assertNotIn("secret-db-path", status.get_data(as_text=True))
            stopped = self.client.post("/api/mini-services/audio-output/stop", json={}, headers=self.headers)
            self.assertEqual(200, stopped.status_code)
        worker.stop()
        worker.root = previous_root
        worker.scan_result = previous_scan
        worker.next_scan = previous_next_scan

    def test_windows_receiver_scan_reports_unverified_default_without_registering_sink(self):
        with patch("app.audio_output_discovery.platform.system", return_value="Windows"), patch("app.audio_output_discovery.shutil.which", return_value="ffplay"), patch("app.audio_output_admin._store") as output_store:
            result = self.client.post("/api/mini-services/audio-receiver/scan", json={}, headers=self.headers)
            self.assertEqual(200, result.status_code)
            self.assertEqual("default", result.json["targets"][0]["id"])
            self.assertEqual("unknown", result.json["targets"][0]["state"])
            self.assertIn("Hardware nicht geprüft", result.json["scope"])
            output_store.assert_not_called()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "mini.json"
        self.user = {"id": 1, "is_admin": True, "is_disabled": False}
        environment = patch.dict(os.environ, {"SIMPLEOFFICE_MINI_SERVICES_CONFIG": str(self.path)})
        environment.start(); self.addCleanup(environment.stop)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, TEST_CSRF_PROTECTION=True, SECRET_KEY="test-secret")
        self.app.register_blueprint(bp)
        from app.audio_output_admin import bp as audio_admin_bp
        self.app.register_blueprint(audio_admin_bp)
        self.app.add_url_rule("/login", endpoint="auth.login", view_func=lambda: "Login")
        self.app.before_request(lambda: setattr(g, "user", self.user))
        self.app.before_request(protect_browser_mutation)
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "x" * 40
        self.headers = {"X-CSRF-Token": "x" * 40}
        patcher = patch("app.mini_services_api.default_config_path", return_value=self.path)
        patcher.start(); self.addCleanup(patcher.stop)
        patcher = patch("app.mini_services_api.audit")
        patcher.start(); self.addCleanup(patcher.stop)

    def test_auth_admin_and_csrf_are_required(self):
        self.user = None
        self.assertEqual(302, self.client.get("/api/mini-services").status_code)
        self.user = {"is_admin": False, "is_disabled": False}
        self.assertEqual(403, self.client.get("/api/mini-services").status_code)
        self.user["is_admin"] = True
        self.assertEqual(403, self.client.post("/api/mini-services/sip/start", json={}).status_code)

    def test_missing_worker_returns_actionable_503(self):
        response = self.client.post("/api/mini-services/sip/start", json={}, headers=self.headers)
        self.assertEqual(503, response.status_code)
        self.assertEqual("worker_unavailable", response.json["code"])

    def test_api_queues_and_reports_worker_result(self):
        write_status({"state": "running"}, self.path)
        response = self.client.post("/api/mini-services/sip/start", json={}, headers=self.headers)
        self.assertEqual(202, response.status_code)
        store = ControlStore(self.path)
        command = store.claim()
        store.finish(command["id"], True, {"state": "running"})
        result = self.client.get("/api/mini-services/operations/" + response.json["id"])
        self.assertEqual("completed", result.json["state"])
        self.assertEqual("no-store", result.headers["Cache-Control"])

    def test_scan_reports_count_time_and_interfaces(self):
        with patch("app.network_system_status.network_interfaces", return_value=[{"name": "eth0", "ipv4": ["192.168.2.1/24"]}]):
            response = self.client.post("/api/mini-services/dhcp/scan", json={}, headers=self.headers)
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, response.json["count"])
        self.assertEqual("completed", self.client.get("/api/mini-services/dhcp").json["scan"]["state"])

    def test_unknown_actions_and_settings_are_rejected(self):
        self.assertEqual(404, self.client.post("/api/mini-services/sip/shell", json={}, headers=self.headers).status_code)
        self.assertEqual(400, self.client.post("/api/mini-services/sip/settings", json={"enabled": "false"}, headers=self.headers).status_code)

    def test_audio_storage_failure_does_not_hide_network_and_boot_status(self):
        with patch("app.audio_streamer_config.settings", side_effect=sqlite3.OperationalError("sensitive")), patch("app.audio_output_worker.worker.settings", side_effect=sqlite3.OperationalError("sensitive")):
            response = self.client.get("/api/mini-services")
        self.assertEqual(200, response.status_code)
        states = {row["id"]: row["state"] for row in response.json["services"]}
        self.assertEqual("degraded", states["audio-sender"])
        self.assertEqual("degraded", states["audio-output"])
        self.assertIn("http-boot", states)
        self.assertIn("dhcp", states)
        self.assertNotIn("sensitive", response.get_data(as_text=True))

    def test_common_catalog_includes_existing_audio_owners(self):
        result = self.client.get("/api/mini-services")
        self.assertEqual(200, result.status_code)
        services = {row["id"]: row for row in result.json["services"]}
        for name in ("audio-sender", "audio-receiver", "audio-output"):
            self.assertEqual("web", services[name]["owner"])
            self.assertIn("health", services[name])


if __name__ == "__main__":
    unittest.main()

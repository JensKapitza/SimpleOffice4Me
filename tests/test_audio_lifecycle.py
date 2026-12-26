import tempfile
import sqlite3
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app.audio_streamer import LiveAudioManager, decoder_command, WindowsReceiverOutputRequired
from app.audio_streamer_config import validate_settings, settings
from flask import Flask, g
from app.audio_streamer_admin import bp
from app.security_controls import protect_browser_mutation


class AudioSettingsTests(unittest.TestCase):
    def test_storage_failure_does_not_abort_other_audio_autostarts(self):
        manager = LiveAudioManager()
        with patch.object(manager, "_ensure_monitor"), patch("app.audio_streamer_config.settings", side_effect=[sqlite3.OperationalError("locked"), {"enabled": False}]) as read:
            manager.start_background()
        self.assertEqual(2, read.call_count)
        self.assertEqual("failed", manager.states["sender"].state)
        self.assertEqual("stopped", manager.states["receiver"].state)

    def test_defaults_do_not_capture_microphone_on_start(self):
        for service in ("sender", "receiver"):
            self.assertFalse(validate_settings(service, {})["autostart"])

    def test_invalid_types_addresses_and_capture_options(self):
        for service, value in (
            ("sender", {"autostart": "false"}), ("sender", {"source": "bad\x00source"}),
            ("sender", {"bitrate_kbps": 1000}), ("sender", {"destinations": "host"}),
            ("receiver", {"port": 1}), ("receiver", {"bind": "0.0.0.0"}),
            ("receiver", {"bind": "239.0.0.1"}), ("receiver", {"virtual_microphone": "false"}),
            ("sender", {"retry_limit": 100}), ("sender", {"autostart": True}),
        ):
            with self.subTest(service=service, value=value), self.assertRaises(ValueError):
                validate_settings(service, value)

    def test_settings_persist_in_existing_audio_database(self):
        with tempfile.TemporaryDirectory() as temp, patch("app.audio_streamer_config.default_config_path", return_value=Path(temp) / "mini.json"):
            first = settings("sender", {"source": "usb-mic", "destinations": [{"host": "192.168.1.30", "port": 5004}]})
            self.assertEqual(first, settings("sender"))
            self.assertTrue((Path(temp) / "audio/audio-output.sqlite3").is_file())

    def test_decoder_binds_only_requested_interface(self):
        with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"):
            command = decoder_command("stream.sdp", "127.0.0.1")
        self.assertEqual("127.0.0.1", command[command.index("-localaddr") + 1])

    def test_decoder_resolves_managed_ffmpeg_from_explicit_document_root(self):
        with patch("app.audio_streamer.resolve_command", return_value="/private/components/ffmpeg/bin/ffmpeg") as resolve:
            command = decoder_command("stream.sdp", "127.0.0.1", "/private/documents")
        resolve.assert_called_once_with("ffmpeg", "/private/documents")
        self.assertEqual("/private/components/ffmpeg/bin/ffmpeg", command[0])


class AudioLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.manager = LiveAudioManager()
        self.addCleanup(self.manager.stop_all)
        patcher = patch.object(self.manager, "_ensure_monitor")
        patcher.start(); self.addCleanup(patcher.stop)
        self.process = Mock(pid=123, stdin=None, stdout=None)
        self.process.poll.return_value = None
        self.targets = [{"host": "127.0.0.1", "port": 5004}]

    def start(self):
        return self.manager.start_sender(source="default", backend="pulse", destinations=self.targets)

    def test_repeated_start_and_stop_are_idempotent(self):
        with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process) as popen:
            self.start(); self.start()
            self.assertEqual(1, popen.call_count)
            self.manager.stop_sender(); self.manager.stop_sender()
            self.assertEqual(1, self.process.terminate.call_count)
            self.start()
            self.assertEqual(2, popen.call_count)

    def test_manager_keeps_component_root_for_future_stream_restarts(self):
        self.manager.set_document_root("/private/documents")
        with patch("app.audio_streamer.resolve_command", return_value="/private/ffmpeg") as resolve, \
                patch("app.audio_streamer.subprocess.Popen", return_value=self.process):
            self.start()
        self.assertTrue(any(call.args == ("ffmpeg", Path("/private/documents"))
                            for call in resolve.call_args_list))
        self.assertEqual(Path("/private/documents"), self.manager.document_root)

    def test_invalid_config_does_not_stop_active_stream(self):
        with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process):
            self.start()
            with self.assertRaises(ValueError):
                self.manager.start_sender(source="default", backend="invalid", destinations=self.targets)
            self.process.terminate.assert_not_called()
            self.assertTrue(self.manager.status()["sender"]["running"])

    def test_configured_restart_missing_tool_preserves_running_sender_and_settings(self):
        current = validate_settings("sender", {"destinations": self.targets})
        with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process):
            self.start()
        with patch("app.audio_streamer_config.settings", return_value=current) as saved, patch("app.audio_streamer.shutil.which", return_value=None):
            with self.assertRaises(RuntimeError):
                self.manager.configured_start("sender", {"source": "changed"}, restart=True)
            saved.assert_called_once_with("sender")
        self.process.terminate.assert_not_called()
        self.assertTrue(self.manager.status()["sender"]["running"])
        self.assertEqual("default", self.manager.requested["sender"]["source"])

    def test_configured_restart_replaces_identical_sender_after_validation(self):
        current = validate_settings("sender", {"destinations": self.targets})
        with patch("app.audio_streamer_config.settings", return_value=current), patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process) as popen:
            self.start()
            self.manager.configured_start("sender", restart=True)
            self.assertEqual(2, popen.call_count)
            self.assertEqual(1, self.process.terminate.call_count)

    def test_configured_restart_storage_failure_preserves_sender(self):
        current = validate_settings("sender", {"destinations": self.targets})
        with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process):
            self.start()
            with patch("app.audio_streamer_config.settings", side_effect=[current, sqlite3.OperationalError("locked")]):
                with self.assertRaises(sqlite3.OperationalError):
                    self.manager.configured_start("sender", restart=True)
        self.process.terminate.assert_not_called()
        self.assertTrue(self.manager.status()["sender"]["running"])

    def test_configured_windows_receiver_restart_rejects_unsupported_selection_before_stop(self):
        current = validate_settings("receiver", {"speaker_devices": ["default"], "virtual_microphone": False})
        receiver = self.manager.receiver = Mock()
        with patch("app.audio_streamer_config.settings", return_value=current) as saved, patch("app.audio_streamer.platform.system", return_value="Windows"), patch("app.audio_streamer.shutil.which", return_value="ffplay"):
            with self.assertRaises(ValueError):
                self.manager.configured_start("receiver", {"virtual_microphone": True}, restart=True)
            saved.assert_called_once_with("receiver")
        receiver.stop.assert_not_called()
        self.assertIs(receiver, self.manager.receiver)

    def test_windows_sender_uses_existing_idempotent_lifecycle_and_recovery(self):
        with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process) as popen:
            for _ in range(2):
                self.manager.start_sender(source="USB Mic", backend="dshow", destinations=self.targets)
            self.assertEqual(1, popen.call_count)
            self.assertIn("audio=USB Mic", popen.call_args.args[0])
            self.process.poll.return_value = 1
            self.manager.recover()
            self.assertEqual("failed", self.manager.states["sender"].state)
            self.manager.states["sender"].retry_at = 0.01
            self.process.poll.return_value = None
            self.manager.recover()
            self.assertEqual(2, popen.call_count)
            self.assertIn("audio=USB Mic", popen.call_args.args[0])
            self.manager.stop_sender()
            self.manager.stop_sender()
            self.assertFalse(self.manager.status()["sender"]["running"])

    def test_crash_has_bounded_recovery_and_explicit_stop_cancels_it(self):
        with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process) as popen:
            self.start()
            self.process.poll.return_value = 1
            self.manager.recover()
            state = self.manager.states["sender"]
            self.assertEqual("failed", state.state)
            self.assertEqual(1, state.retry_count)
            state.retry_at = 0.01
            self.process.poll.return_value = None
            self.manager.recover()
            self.assertEqual(2, popen.call_count)
            self.assertEqual("running", self.manager.states["sender"].state)
            self.manager.stop_sender()
            self.manager.recover()
            self.assertEqual(2, popen.call_count)

    def test_missing_dependency_can_recover_after_reappearing(self):
        with tempfile.TemporaryDirectory() as temp, patch("app.audio_streamer_config.default_config_path", return_value=Path(temp) / "mini.json"):
            with patch("app.audio_streamer.shutil.which", return_value=None):
                with self.assertRaises(RuntimeError):
                    self.manager.configured_start("sender", {"destinations": self.targets})
            self.assertEqual("failed", self.manager.states["sender"].state)
            self.manager.states["sender"].retry_at = 0.01
            with patch("app.audio_streamer.shutil.which", return_value="ffmpeg"), patch("app.audio_streamer.subprocess.Popen", return_value=self.process):
                self.manager.recover()
            self.assertTrue(self.manager.status()["sender"]["running"])

    def test_receiver_needs_live_fanout_and_playback_in_addition_to_decoder(self):
        decoder = Mock(); decoder.poll.return_value = None
        player = Mock(); player.poll.return_value = 1
        thread = Mock(); thread.is_alive.return_value = True
        self.manager.receiver = Mock(decoder=decoder, players=[player], thread=thread)
        self.assertFalse(self.manager._receiver_alive())
        player.poll.return_value = None
        self.assertTrue(self.manager._receiver_alive())


    def test_receiver_decoder_status_is_not_playback_and_expires(self):
        receiver = Mock(port=5004, bind="127.0.0.1", outputs=["default"],
                        virtual_sink="", module_id=None, bytes_received=3840, last_audio_at=100.0)
        self.manager.receiver = receiver
        self.manager.states["receiver"].state = "running"
        try:
            for now, alive, expected in ((100.0, True, True), (109.999, True, True),
                                          (110.0, True, False), (99.0, True, False), (101.0, False, False)):
                with self.subTest(now=now, alive=alive), patch.object(
                    self.manager, "_receiver_alive", return_value=alive
                ), patch("app.audio_streamer.time.time", return_value=now):
                    row = self.manager.status()["receiver"]
                    if alive:
                        self.assertEqual(expected, row["health"]["ok"])
                        self.assertIn("Wiedergabe nicht bestätigt" if expected else "wartet auf Audiodaten",
                                      row["health"]["message"])
                    else:
                        self.assertFalse(row["running"])
            receiver.bytes_received = 0
            with patch.object(self.manager, "_receiver_alive", return_value=True), patch(
                "app.audio_streamer.time.time", return_value=101.0
            ):
                self.assertFalse(self.manager.status()["receiver"]["health"]["ok"])
        finally:
            self.manager.receiver = None


class AudioApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, TEST_CSRF_PROTECTION=True, SECRET_KEY="test")
        self.app.register_blueprint(bp)
        self.user = {"is_admin": True, "is_disabled": False}
        self.app.before_request(lambda: setattr(g, "user", self.user))
        self.app.before_request(protect_browser_mutation)
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_csrf_token"] = "x" * 40
        self.headers = {"X-CSRF-Token": "x" * 40}
        for target, value in (("app.audio_streamer_config.default_config_path", Path(self.temp.name) / "mini.json"), ("app.audio_streamer_admin.audit", None)):
            patcher = patch(target, return_value=value)
            patcher.start(); self.addCleanup(patcher.stop)

    def test_settings_api_rejects_forgery_and_invalid_bool(self):
        url = "/admin/mini-services/audio/streamer/sender/settings"
        self.assertEqual(403, self.client.post(url, json={"enabled": False}).status_code)
        self.assertEqual(400, self.client.post(url, json={"autostart": "true"}, headers=self.headers).status_code)
        self.assertEqual(200, self.client.post(url, json={"source": "usb-microphone"}, headers=self.headers).status_code)
        self.assertEqual("usb-microphone", self.client.get("/admin/mini-services/audio/streamer/settings").json["sender"]["source"])
        self.user["is_admin"] = False
        self.assertEqual(403, self.client.get("/admin/mini-services/audio/streamer/settings").status_code)

    def test_windows_receiver_scan_reset_and_old_settings_remain_editable(self):
        base = "/admin/mini-services/audio/streamer"
        with patch("app.audio_streamer_admin.platform.system", return_value="Windows"), patch("app.audio_output_discovery.shutil.which", return_value="ffplay"), patch("app.audio_streamer_admin.manager.stop_receiver"):
            result = self.client.get(base + "/outputs")
            self.assertEqual(200, result.status_code)
            self.assertEqual("unknown", result.json["outputs"][0]["state"])
            self.assertIn("keine Hardwareprüfung", result.json["message"])
            self.assertEqual(403, self.client.post(base + "/receiver/reset").status_code)
            old = {"virtual_microphone": True, "speaker_devices": ["old-pulse-sink"]}
            self.assertEqual(200, self.client.post(base + "/receiver/settings", json=old, headers=self.headers).status_code)
            self.assertEqual(200, self.client.get(base + "/settings").status_code)
            reset = self.client.post(base + "/receiver/reset", headers=self.headers)
            self.assertEqual(200, reset.status_code)
            self.assertFalse(reset.json["virtual_microphone"])
            self.assertEqual(["default"], reset.json["speaker_devices"])
            self.user["is_admin"] = False
            self.assertEqual(403, self.client.get(base + "/outputs").status_code)

    def test_windows_missing_ffplay_has_actionable_diagnostic_on_scan_start_and_restart(self):
        base = "/admin/mini-services/audio/streamer"
        language = "de"
        self.app.before_request(lambda: setattr(g, "language", language))
        manager = LiveAudioManager()
        with patch("app.audio_streamer_admin.manager", manager), patch(
            "app.audio_streamer.platform.system", return_value="Windows"
        ), patch("app.audio_streamer.resolve_command", return_value="ffmpeg.exe"), patch(
            "app.audio_output_discovery.resolve_command", return_value=None
        ), patch.object(manager, "_ensure_monitor"), patch("app.audio_streamer.subprocess.Popen") as launch:
            before = self.client.get(base + "/settings").json["receiver"]
            for language in ("de", "en"):
                for method, suffix in (("GET", "/outputs"), ("POST", "/receiver/start"), ("POST", "/receiver/restart")):
                    with self.subTest(language=language, suffix=suffix):
                        args = {"json": {}, "headers": self.headers} if method == "POST" else {}
                        result = self.client.open(base + suffix, method=method, **args)
                        self.assertEqual(503, result.status_code)
                        self.assertEqual("windows_ffplay_missing", result.json["code"])
                        self.assertIn("ffplay.exe", result.json["error"])
                        self.assertIn("Windows", result.json["error"])
                        self.assertIn("starte SimpleOffice neu" if language == "de" else "restart SimpleOffice",
                                      result.json["error"])
            self.assertEqual(before, self.client.get(base + "/settings").json["receiver"])
            launch.assert_not_called()

    def test_windows_missing_ffmpeg_is_separate_and_preserves_settings(self):
        base = "/admin/mini-services/audio/streamer"
        language = "de"
        self.app.before_request(lambda: setattr(g, "language", language))
        self.app.config["DOCUMENT_ROOT"] = self.temp.name
        manager = LiveAudioManager()
        with patch("app.audio_streamer_admin.manager", manager), patch(
            "app.audio_streamer.platform.system", return_value="Windows"
        ), patch("app.audio_streamer.resolve_command", return_value=None), patch(
            "app.audio_output_discovery.resolve_command", return_value=None
        ) as discover, patch.object(manager, "_ensure_monitor"), patch(
            "app.audio_streamer.subprocess.Popen"
        ) as launch, patch.object(manager, "stop_receiver") as stop:
            value = {"backend": "dshow", "source": "synthetic mic",
                     "destinations": [{"host": "127.0.0.1", "port": 5004}]}
            self.assertEqual(200, self.client.post(base + "/sender/settings", json=value, headers=self.headers).status_code)
            before = self.client.get(base + "/settings").json
            for language in ("de", "en"):
                for method, suffix in (("GET", "/inputs?backend=dshow"), ("POST", "/receiver/start"),
                                       ("POST", "/receiver/restart"), ("POST", "/sender/start"),
                                       ("POST", "/sender/restart")):
                    with self.subTest(language=language, suffix=suffix):
                        args = {"json": {}, "headers": self.headers} if method == "POST" else {}
                        response = self.client.open(base + suffix, method=method, **args)
                        self.assertEqual(503, response.status_code)
                        self.assertEqual("windows_ffmpeg_missing", response.json["code"])
                        self.assertIn("ffmpeg.exe", response.json["error"])
                        self.assertNotIn(self.temp.name, response.json["error"])
            self.assertEqual(before, self.client.get(base + "/settings").json)
            discover.assert_any_call("ffmpeg", self.temp.name)
            launch.assert_not_called()
            stop.assert_not_called()

    def test_windows_no_local_playback_is_persisted_without_starting_receiver(self):
        base = "/admin/mini-services/audio/streamer"
        manager = LiveAudioManager()
        value = {"speaker_devices": [], "virtual_microphone": False}
        with patch("app.audio_streamer_admin.manager", manager), patch(
            "app.audio_streamer.platform.system", return_value="Windows"
        ), patch("app.audio_output_discovery.resolve_command", return_value="ffplay.exe"), patch(
            "app.audio_streamer._receiver_preflight"
        ) as preflight, patch("app.audio_streamer.subprocess.Popen") as launch:
            response = self.client.post(base + "/receiver/settings", json=value, headers=self.headers)
            self.assertEqual(200, response.status_code)
            self.assertEqual([], response.json["speaker_devices"])
            self.assertEqual("default", self.client.get(base + "/outputs").json["outputs"][0]["id"])
            response = self.client.post(base + "/receiver/start", json={}, headers=self.headers)
            self.assertEqual(400, response.status_code)
            self.assertEqual("windows_receiver_output_required", response.json["code"])
            self.assertEqual([], self.client.get(base + "/settings").json["receiver"]["speaker_devices"])
            with self.assertRaises(WindowsReceiverOutputRequired):
                manager.start_receiver(port=5004, speaker_devices=[], virtual_microphone=False)
            preflight.assert_not_called()
            launch.assert_not_called()

    def test_missing_dependency_error_does_not_expose_exception(self):
        with patch("app.audio_streamer_admin.manager.configured_start", side_effect=RuntimeError("token=secret")):
            result = self.client.post("/admin/mini-services/audio/streamer/sender/start", json={}, headers=self.headers)
        self.assertEqual(503, result.status_code)
        self.assertNotIn("secret", result.get_data(as_text=True))

    def test_windows_scan_and_persistent_selection_are_admin_only(self):
        url = "/admin/mini-services/audio/streamer/inputs?backend=dshow"
        self.app.config['DOCUMENT_ROOT'] = self.temp.name
        with patch("app.audio_streamer_admin.discover_microphone_inputs", return_value=[{"id": "USB Mic", "backend": "dshow"}]) as scan:
            self.assertEqual(200, self.client.get(url).status_code)
            scan.assert_called_once_with("dshow", document_root=self.temp.name)
            self.user["is_admin"] = False
            self.assertEqual(403, self.client.get(url).status_code)
            self.assertEqual(1, scan.call_count)
        self.user["is_admin"] = True
        data = {"backend": "dshow", "source": "USB Mic"}
        url = "/admin/mini-services/audio/streamer/sender/settings"
        self.assertEqual(403, self.client.post(url, json=data).status_code)
        self.assertEqual(200, self.client.post(url, json=data, headers=self.headers).status_code)
        stored = self.client.get("/admin/mini-services/audio/streamer/settings").json["sender"]
        self.assertEqual("dshow", stored["backend"])
        self.assertEqual("USB Mic", stored["source"])


if __name__ == "__main__":
    unittest.main()

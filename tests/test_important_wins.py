from __future__ import annotations

import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ImportantWinsRegressionTests(unittest.TestCase):
    def read(self, relative: str) -> str:
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_manifest_tracks_exactly_100_wins(self):
        text = self.read("docs/100-important-wins-2026-09.md")
        numbers = [int(value) for value in re.findall(r"(?m)^(\d+)\. ", text)]
        self.assertEqual(numbers, list(range(1, 101)))

    def test_csrf_is_same_origin_and_covers_xhr(self):
        text = self.read("static/js/security.js")
        self.assertIn("isSameOrigin", text)
        self.assertIn("formaction", text)
        self.assertIn("XMLHttpRequest.prototype.send", text)
        self.assertIn("X-CSRF-Token", text)

    def test_global_ui_has_form_and_mobile_safety(self):
        text = self.read("static/js/global_ui.js")
        self.assertIn('form.dataset.submitting === "true"', text)
        self.assertIn('aria-invalid', text)
        self.assertIn('loading = "lazy"', text)
        self.assertIn('table-responsive', text)

    def test_global_ui_adds_contextual_help_to_form_fields(self):
        text = self.read("static/js/global_ui.js")
        self.assertIn('root.querySelectorAll?.("input, select, textarea").forEach(enhanceFieldHelp)', text)
        self.assertIn('control.dataset.help', text)
        self.assertIn('data-bs-toggle', text)
        self.assertIn('aria-describedby', text)
        self.assertIn('MutationObserver', text)
        css = self.read("static/css/quality-wins.css")
        self.assertIn('.so-field-help', css)
        self.assertIn('cursor: help', css)

    def test_service_worker_keeps_sensitive_app_data_out_of_cache(self):
        text = self.read("static/service-worker.js")
        cache_version = re.search(r'CACHE_NAME = `\$\{CACHE_PREFIX\}v([1-9][0-9]*)`;', text)
        self.assertIsNotNone(cache_version, "The app shell must keep a versioned cache")
        self.assertGreaterEqual(int(cache_version.group(1)), 2)
        self.assertIn('url.pathname.startsWith("/static/")', text)
        self.assertIn('request.headers.has("range")', text)
        self.assertIn('no-store', text)
        self.assertIn('navigationPreload.enable()', text)
        self.assertIn('Promise.all(SHELL_ASSETS.map', text)
        self.assertNotIn('Promise.allSettled(SHELL_ASSETS.map', text)
        self.assertNotIn('await self.skipWaiting()', text)

    def test_pwa_update_path_is_explicit(self):
        text = self.read("static/js/pwa.js")
        self.assertIn('updateViaCache: "none"', text)
        self.assertIn('SKIP_WAITING', text)
        self.assertIn('visibilitychange', text)
        self.assertIn('simpleoffice:pwa-update-available', text)

    def test_layout_loads_quality_layer_and_update_controls(self):
        text = self.read("templates/layout.html")
        self.assertIn("quality-wins.css", text)
        self.assertIn('id="network-offline-banner"', text)
        self.assertIn('id="pwa-update-banner"', text)
        self.assertIn('viewport-fit=cover', text)
        self.assertIn('role="status" aria-live="polite"', text)

    def test_android_wrapper_guards_api_and_preserves_state(self):
        text = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java")
        self.assertIn("Build.VERSION.SDK_INT >= Build.VERSION_CODES.O", text)
        self.assertIn("WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)", text)
        self.assertIn("webView.restoreState(state)", text)
        self.assertIn("webView.saveState(outState)", text)
        self.assertIn("connection.setUseCaches(false)", text)
        self.assertIn("RUNTIME_VERSION", text)
        self.assertIn("mainFrameLoadFailed", text)

    def test_android_wrapper_bridges_camera_nfc_and_file_picker(self):
        manifest = self.read("android/apk/app/src/main/AndroidManifest.xml")
        activity = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java")
        self.assertIn('android.permission.CAMERA', manifest)
        self.assertIn('android.permission.NFC', manifest)
        self.assertIn('android.hardware.camera.any', manifest)
        self.assertIn('android.hardware.nfc', manifest)
        self.assertIn('WebChromeClient', activity)
        self.assertRegex(
            activity,
            r"RESOURCE_VIDEO_CAPTURE\.equals\(resource\)\)\s*\{\s*return Manifest\.permission\.CAMERA;",
        )
        self.assertIn("MainActivity.this.requestPermissions(permissions, WEB_CAPTURE_PERMISSION_REQUEST)", activity)
        self.assertIn('addJavascriptInterface(new NativeBridge(), "SimpleOfficeAndroid")', activity)
        self.assertIn('NfcAdapter.FLAG_READER_NFC_A', activity)
        self.assertIn('onShowFileChooser', activity)
        self.assertIn('isTrustedLocalOrigin', activity)
        self.assertIn('nativeBridgeToken.equals(token)', activity)

    def test_android_has_native_barcode_fallback(self):
        manifest = self.read("android/apk/app/src/main/AndroidManifest.xml")
        gradle = self.read("android/apk/app/build.gradle")
        activity = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java")
        self.assertIn('play-services-code-scanner:16.1.0', gradle)
        self.assertIn('android:value="barcode_ui"', manifest)
        self.assertIn('GmsBarcodeScanning.getClient(this)', activity)
        self.assertIn('startBarcodeScan(String token)', activity)
        self.assertIn("event.target.closest('#start-barcode,#shopping-barcode-scan')", activity)
        self.assertIn("if(!shopping&&('BarcodeDetector' in window))return", activity)
        self.assertIn("document.getElementById('shopping-barcode')", activity)
        self.assertIn("document.getElementById(shopping?'shopping-scan-status':'scan-status')", activity)
        self.assertIn("shopping||document.getElementById('barcode')", activity)
        self.assertIn("document.getElementById('lookup-book')", activity)

    def test_android_has_native_audio_streaming(self):
        manifest = self.read("android/apk/app/src/main/AndroidManifest.xml")
        activity = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java")
        audio_ui = self.read("static/js/android_live_audio.js")
        sender = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/AndroidAudioSender.java")
        receiver = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/AndroidAudioReceiver.java")
        coordinator = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/AndroidAudioStreamer.java")
        self.assertIn('android.permission.RECORD_AUDIO', manifest)
        self.assertIn('android.hardware.microphone', manifest)
        self.assertIn('startAudioSender(String token', activity)
        self.assertIn('startAudioReceiver(String token', activity)
        self.assertIn('Android Systemmikrofon', audio_ui)
        self.assertIn('Android Systemausgabe', audio_ui)
        capture = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/AndroidMicrophoneOpus.java")
        self.assertIn('AndroidMicrophoneOpus.run(bitrateKbps, running::get', sender)
        self.assertIn('new RtpOutput(transport, resolvedTargets)::send', sender)
        self.assertIn('MediaRecorder.AudioSource.MIC', capture)
        self.assertIn('MediaFormat.MIMETYPE_AUDIO_OPUS', capture)
        self.assertIn('recorder.startRecording()', capture)
        self.assertIn('output.offer(opus, info.presentationTimeUs)', capture)
        self.assertIn('recorder.release()', capture)
        self.assertIn('stopCodec(encoder)', capture)
        self.assertIn('RTP_PAYLOAD_TYPE = 111', sender)
        self.assertIn('AudioTrack', receiver)
        self.assertIn('DatagramSocket', receiver)
        self.assertIn('MAX_TARGETS = 16', coordinator)
        self.assertIn('Build.VERSION_CODES.Q', coordinator)

    def test_android_javascript_bridge_is_thread_safe(self):
        activity = self.read("android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java")
        match = re.search(
            r"private boolean bridgeAllowed\(String token\) \{(?P<body>.*?)\n    \}",
            activity,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        body = match.group("body")
        self.assertIn("nativeBridgeToken.equals(token)", body)
        self.assertIn("localPageVisible", body)
        self.assertNotIn("webView", body)
        self.assertNotIn("getUrl", body)
        self.assertIn('return "runtime-error";', activity)

    def test_android_version_tracks_project_version(self):
        text = self.read("android/apk/app/build.gradle")
        project = self.read("pyproject.toml")
        self.assertRegex(
            project,
            r'(?ms)^\[project\].*?^version\s*=\s*["\x27]\d+\.\d+\.\d+["\x27]',
        )
        self.assertIn("file('../../../pyproject.toml')", text)
        self.assertIn("versionCode appVersionCode", text)
        self.assertIn("versionName appVersionName", text)
        self.assertIn("buildConfig true", text)


if __name__ == "__main__":
    unittest.main()

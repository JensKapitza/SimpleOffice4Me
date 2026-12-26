"""Check Android WebView permission wiring; JUnit covers the permission flow itself."""
from pathlib import Path
import unittest
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
JAVA = ROOT / "android/apk/app/src/main/java/de/simpleoffice4me/android/MainActivity.java"
MANIFEST = ROOT / "android/apk/app/src/main/AndroidManifest.xml"


class AndroidWebViewMicrophonePermissionTests(unittest.TestCase):
    def test_manifest_declares_microphone(self):
        manifest = MANIFEST.read_text(encoding="utf-8")
        self.assertIn('<uses-permission android:name="android.permission.RECORD_AUDIO"', manifest)
        self.assertIn('<uses-feature android:name="android.hardware.microphone" android:required="false"', manifest)

    def test_webview_routes_only_trusted_media_requests_to_android(self):
        source = JAVA.read_text(encoding="utf-8")
        self.assertRegex(
            source,
            r"RESOURCE_AUDIO_CAPTURE\.equals\(resource\)\)\s*\{\s*return Manifest\.permission\.RECORD_AUDIO;",
        )
        self.assertIn("isTrustedLocalOrigin(request.getOrigin())", source)
        self.assertIn("webPermissionFlow.request(request, request.getResources())", source)
        self.assertIn("webPermissionFlow.onPermissionResult(permissions, granted)", source)
        self.assertIn("webPermissionFlow.cancel(request)", source)

    def test_activity_distinguishes_permission_dialog_pause_from_stop_or_navigation(self):
        source = JAVA.read_text(encoding="utf-8")
        pause = source.split("protected void onPause()", 1)[1].split("protected void onResume()", 1)[0]
        resume = source.split("protected void onResume()", 1)[1].split("protected void onStop()", 1)[0]
        stop = source.split("protected void onStop()", 1)[1].split("protected void onSaveInstanceState", 1)[0]
        navigation = source.split("public void onPageStarted(", 1)[1].split("public void onPageFinished(", 1)[0]
        self.assertIn("webPermissionFlow.setResumed(false)", pause)
        self.assertNotIn("webPermissionFlow.denyPending()", pause)
        self.assertLess(resume.index("navigateToPendingIntent"), resume.index("webPermissionFlow.setResumed(true)"))
        self.assertIn("webPermissionFlow.denyPending()", stop)
        self.assertIn("webPermissionFlow.denyPending()", navigation)

    def test_native_webview_errors_use_localized_android_resources_and_codes_only(self):
        source = JAVA.read_text(encoding="utf-8")
        callback = source.split("public void onReceivedError(", 1)[1].split("webView.setDownloadListener", 1)[0]
        self.assertIn("getString(R.string.webview_load_failed, error.getErrorCode())", callback)
        self.assertIn("getString(R.string.webview_http_server_error, errorResponse.getStatusCode())", callback)
        http_error = callback.split("public void onReceivedHttpError(", 1)[1]
        self.assertIn("request.isForMainFrame() && errorResponse.getStatusCode() >= 500", http_error)
        self.assertNotIn("request.getUrl()", http_error)
        self.assertNotIn("error.getDescription()", callback)
        resource = MANIFEST.parent / "res"
        for folder, expected in (
            ("values", ("Could not load the page. (Error %1$d)", "Server error while loading the page (HTTP %1$d).")),
            ("values-de", ("Seite konnte nicht geladen werden. (Fehler %1$d)", "Serverfehler beim Laden der Seite (HTTP %1$d).")),
        ):
            with self.subTest(folder=folder):
                root = ElementTree.parse(resource / folder / "webview_status_strings.xml").getroot()
                messages = {node.attrib["name"]: node.text for node in root.findall("string")}
                self.assertEqual(expected, (messages["webview_load_failed"], messages["webview_http_server_error"]))


    def test_native_startup_phases_and_readiness_use_bounded_safe_status(self):
        source = JAVA.read_text(encoding="utf-8")
        startup = source.split("private void prepareAndStartBackend()", 1)[1].split(
            "private final String sftpLifecycleOwner", 1)[0]
        self.assertLess(startup.index('startupPhase = "ASSETS"'), startup.index("syncRuntimeAssets(runtimeRoot)"))
        self.assertLess(startup.index('startupPhase = "PYTHON"'), startup.index("Python.start("))
        self.assertLess(startup.index('startupPhase = "BACKEND"'), startup.index("waitForBackend()"))
        self.assertLess(startup.index("waitForBackend()"), startup.index("bundledBackendReady = true"))
        self.assertIn("getString(R.string.startup_failed, startupPhase, BuildConfig.VERSION_NAME)", startup)
        self.assertNotIn("error.getMessage()", startup)
        self.assertNotIn("error.getClass()", startup)
        readiness = source.split("private void waitForBackend()", 1)[1].split(
            "private static void copyAssetTree", 1)[0]
        self.assertIn("new URL(LOCAL_URL).openConnection()", readiness)
        self.assertIn("setInstanceFollowRedirects(false)", readiness)
        self.assertIn('AndroidBackendReadiness.isReady(statusCode, connection.getHeaderField("Location"))', readiness)
        self.assertNotIn("statusCode < 500", readiness)
        self.assertIn("connection.disconnect()", readiness)
        self.assertIn("getString(R.string.webview_loading)", source)
        for folder in ("values", "values-de"):
            with self.subTest(folder=folder):
                root = ElementTree.parse(MANIFEST.parent / "res" / folder / "webview_status_strings.xml").getroot()
                messages = {node.attrib["name"]: node.text for node in root.findall("string")}
                for name in ("webview_loading", "startup_assets", "startup_python", "startup_backend", "startup_failed"):
                    self.assertTrue(messages[name])
                self.assertIn("%1$s", messages["startup_failed"])
                self.assertIn("%2$s", messages["startup_failed"])


if __name__ == "__main__":
    unittest.main()

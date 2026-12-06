"""Cross-runtime checks for the published sensor kinds, units and bounds."""
import ast
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
JAVA = ROOT / "android/apk/app/src/main/java/de/simpleoffice4me/android"


class AndroidSensorContractTests(unittest.TestCase):
    def test_sensor_kinds_units_and_limits_match_in_python_and_android(self):
        store = ast.parse((ROOT / "app/datalogger_store.py").read_text())
        node = next(x for x in store.body if isinstance(x, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "MOTION_OBSERVATIONS" for t in x.targets))
        expected = {
            kind: (unit, lower, upper) for kind, (_, unit, lower, upper) in ast.literal_eval(node.value).items()
        }
        declarations = re.findall(r'([A-Z_]+)\("([a-z_]+)", "([^"]+)", (-?\d+), (\d+), (?:true|false)\)',
                                  (JAVA / "AndroidMotionSample.java").read_text())
        self.assertEqual(expected, {key: (unit, int(low), int(high)) for _, key, unit, low, high in declarations})
        self.assertEqual(set(expected), {row[1] for row in declarations})
        capture = (JAVA / "AndroidMotionCapture.java").read_text()
        self.assertEqual({row[0] for row in declarations}, set(re.findall(r"case ([A-Z_]+) -> Sensor.TYPE_", capture)))
        self.assertEqual(10, len(expected))
        activity = (JAVA / "MainActivity.java").read_text()
        single = activity.split("public String requestMotion(", 1)[1].split("@JavascriptInterface", 1)[0]
        awake = activity.split("public String requestMotionHoldingScreen(", 1)[1].split("@JavascriptInterface", 1)[0]
        bridge = activity.split("private String requestMotionInternal(", 1)[1].split("@JavascriptInterface", 1)[0]
        self.assertIn("return requestMotionInternal(bridgeToken, nonce, kind, csrf, 0);", single)
        self.assertIn('if (series <= 0) return "blocked";', awake)
        self.assertIn("return requestMotionInternal(token, nonce, kind, csrf, series);", awake)
        for condition in ("bridgeAllowed(bridgeToken)", "AndroidMotionPage.URL.equals(currentWebViewUrl)",
                          "AndroidMotionSample.Kind.byKey(kind) == null", "AndroidDeviceSourcePreview.isCsrf(csrf)"):
            self.assertIn(condition, bridge)
        self.assertIn("motionPage.requested(nonce, kind, csrf, series)", bridge)

    def test_screen_hold_starts_only_after_sensor_preflight_and_clears_with_page(self):
        motion = (JAVA / "AndroidMotionPage.java").read_text()
        callback = motion.split("main.post(() -> {", 1)[1].split("capture.capture(", 1)[0]
        capture_case = callback.split("case CAPTURE -> {", 1)[1]
        self.assertLess(callback.index("case BLOCK -> block(req);"), callback.index("case CAPTURE -> {"))
        self.assertLess(capture_case.index("if (!authorizedOnCurrentPage(req)) return;"), capture_case.index("holdScreen(req);"))
        self.assertIn("screenHold.clear();", motion.split("void clear() {", 1)[1])

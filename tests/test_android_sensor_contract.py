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
        bridge = activity.split("public String requestMotion(", 1)[1].split("@JavascriptInterface", 1)[0]
        self.assertIn("AndroidMotionSample.Kind.byKey(kind) == null", bridge)
        self.assertIn("AndroidMotionPage.URL.equals(currentWebViewUrl)", bridge)
        self.assertIn("AndroidDeviceSourcePreview.isCsrf(csrf)", bridge)

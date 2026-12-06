from pathlib import Path
import runpy
import unittest

build_plan = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                               "app" / "onvif_setup_plan.py"))["build_plan"]


class OnvifSetupPlanTest(unittest.TestCase):
    def setUp(self):
        self.input = {"camera_name": "Eingang", "camera_address": "192.168.1.10",
                      "camera_port": "443", "station_id": "tuer-1"}

    def test_build_only_expected_fields_and_allow_utf8_name(self):
        self.assertEqual({"schema": 1, "type": "onvif-camera-setup", "station_id": "tuer-1",
                          "camera": {"name": "Eingang", "address": "192.168.1.10", "https_port": 443}},
                         build_plan(self.input))

    def test_no_unknown_secret_fields_or_invalid_targets(self):
        for key, bad in (("password", "hidden"), ("camera_address", "127.0.0.1"),
                         ("camera_address", "8.8.8.8"), ("camera_address", "192.168.001.010"),
                         ("camera_address", "https://192.168.1.10"), ("camera_port", "0"),
                         ("camera_port", "65536"), ("station_id", "../"), ("camera_name", "bad\nname")):
            with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                build_plan(self.input | {key: bad})

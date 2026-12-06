from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from wifi_capabilities import probe, summarize


def radio(name, combinations, mesh=False):
    return (f"Wiphy {name}\n"
            "\tSupported interface modes:\n\t\t * managed\n\t\t * AP\n"
            + ("\t\t * mesh point\n" if mesh else "")
            + "\tvalid interface combinations:\n" + combinations + "\n")


class WifiCapabilityTest(unittest.TestCase):
    def test_same_radio_same_channel_valid_only_if_combination_is_declared(self):
        combined = radio("redacted0", "\t * #{ managed } <= 1, #{ AP } <= 1,\n"
                         "\t   total <= 2, #channels <= 1")
        independent = radio("redacted1", "\t * #{ managed, AP } <= 1, total <= 1, #channels <= 1", True)
        result = summarize(combined + independent)
        self.assertEqual({"wifi_capabilities": "observed", "radios": [
            {"mesh_point_declared": False, "ap_client_channels": 1},
            {"mesh_point_declared": True, "ap_client_channels": None},
        ]}, result)
        self.assertNotIn("redacted", repr(result))

    def test_two_radios_and_empty_or_malformed_never_infer_a_combination(self):
        partial = ("Wiphy phy0\n   Supported interface modes:\n    * managed\n"
                   "Wiphy phy1\n   Supported interface modes:\n    * AP\n")
        report = summarize(partial)
        self.assertEqual([None, None], [row["ap_client_channels"] for row in report["radios"]])
        self.assertEqual({"wifi_capabilities": "unavailable", "radios": []}, summarize("unavailable"))
        bad = radio("phy0", " * #{ managed } <= 1, #{ AP } <= 1, #channels <= 1")
        self.assertIsNone(summarize(bad)["radios"][0]["ap_client_channels"])

    @patch.object(Path, "is_file", return_value=True)
    @patch("wifi_capabilities.subprocess.run")
    def test_probe_uses_only_readonly_iw_list_and_reports_timeout(self, run, _is_file):
        run.side_effect = subprocess.TimeoutExpired("iw", 4)
        self.assertEqual({"wifi_capabilities": "unavailable", "reason": "probe_timeout", "radios": []}, probe())
        self.assertEqual([Path("/usr/sbin/iw"), "list"], run.call_args.args[0])

    @patch.object(Path, "is_file", return_value=False)
    @patch("wifi_capabilities.subprocess.run")
    def test_missing_iw_is_not_reported_as_missing_radio(self, run, _is_file):
        self.assertEqual("iw_missing", probe()["reason"])
        run.assert_not_called()

    @patch.object(Path, "is_file", return_value=True)
    @patch("wifi_capabilities.subprocess.run")
    def test_no_radio_failed_and_oversized_results_are_distinct(self, run, _is_file):
        for result, reason in (
            (subprocess.CompletedProcess([], 0, stdout=b""), "no_radio_reported"),
            (subprocess.CompletedProcess([], 0, stdout=b"x" * 262145), "output_too_large"),
        ):
            with self.subTest(reason=reason):
                run.return_value = result
                self.assertEqual({"wifi_capabilities": "unavailable", "reason": reason, "radios": []}, probe())
        run.side_effect = subprocess.CalledProcessError(1, ["iw", "list"], stderr=b"private-device-path")
        self.assertEqual({"wifi_capabilities": "unavailable", "reason": "probe_failed", "radios": []}, probe())



if __name__ == "__main__":
    unittest.main()

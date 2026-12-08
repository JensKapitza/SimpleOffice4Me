from pathlib import Path
import unittest


class StationBrowserTriggerTests(unittest.TestCase):
    def test_station_observation_changes_trigger_html_validation(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github/workflows/manual-browser-screenshots.yml").read_text(encoding="utf-8")
        pr_paths = workflow.split("  pull_request:\n", 1)[1].split("  workflow_dispatch:", 1)[0]
        paths = {line.strip()[2:] for line in pr_paths.splitlines() if line.startswith("      - ")}
        for path in (
            "templates/inventory/intake_station_setup.html",
            "static/js/inventory_station_status.js",
            "tests/test_inventory_station_setup_browser.py",
        ):
            with self.subTest(path=path):
                self.assertIn(path, paths)

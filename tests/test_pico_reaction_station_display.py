import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from station_display import status_pages
finally:
    sys.path.pop(0)


class DisplayTests(unittest.TestCase):
    def test_small_profile_is_paginated_without_losing_identity(self):
        pages = status_pages(14, 2, station_id="A7EF", mode="shortcut", connected=True, master="Werkstatt")
        self.assertGreater(len(pages), 1)
        self.assertEqual("ID: A7EF", pages[0][0])
        self.assertTrue(all(len(page) <= 2 for page in pages))
        self.assertTrue(all(len(line) <= 14 for page in pages for line in page))
        self.assertIn("Unbenannt", "".join(line for page in pages for line in page))
        self.assertIn("Werkstatt", "".join(line for page in pages for line in page))

    def test_large_profile_combines_status_and_no_stale_master_when_disconnected(self):
        pages = status_pages(25, 6, station_id="B69C", name="Garage", mode="game", master="Alter Master")
        self.assertEqual(1, len(pages))
        self.assertEqual(("ID: B69C", "Name: Garage", "Modus: Spiel", "Link: Getrennt", "Master: -"), pages[0])

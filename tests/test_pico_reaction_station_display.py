import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hardware" / "kids-reaction-pico"))
try:
    from display_refresh import RefreshGate
    from station_display import StationDisplay, status_pages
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


    def test_idle_snapshot_uses_one_latest_page_and_never_touches_adapter_in_round(self):
        class Backend:
            columns, rows = 20, 2
            waiting = False
            calls = []

            def busy(self):
                self.calls.append("busy")
                return self.waiting

            def start(self, frame):
                self.calls.append(frame)
                self.waiting = True

        backend = Backend()
        display = StationDisplay(backend, lambda a, b: a - b, name="Werkstatt", wait_ms=100)
        display.update(0, "A7EF", "locked", False)
        self.assertEqual(["busy", ("Snapshot", "ID: A7EF")], backend.calls)
        display.next_page()
        display.update(20, "A7EF", "game", True, round_active=True)
        self.assertEqual(2, len(backend.calls))
        backend.waiting = False
        display.update(30, "A7EF", "shortcut", True)
        display.update(31, "A7EF", "shortcut", True)
        self.assertEqual(("Snapshot", "Name: Werkstatt"), backend.calls[-1])
        backend.waiting = False
        display.update(32, "A7EF", "shortcut", True)
        prior = list(backend.calls)
        display.update(40, "A7EF", "shortcut", True)
        self.assertEqual(prior, backend.calls)

    def test_refresh_completed_during_round_can_show_disconnected_after_round(self):
        class Backend:
            columns, rows = 24, 6

            def __init__(self):
                self.waiting = False
                self.polls = 0
                self.frames = []

            def busy(self):
                self.polls += 1
                return self.waiting

            def start(self, frame):
                self.frames.append(frame)
                self.waiting = True

        backend = Backend()
        display = StationDisplay(backend, lambda a, b: a - b, name="Werkstatt", wait_ms=100)
        display.update(0, "A7EF", "game", True)
        self.assertIn("Link: Verbunden", backend.frames[0])
        display.update(10, "A7EF", "game", True, round_active=True)
        backend.waiting = False
        display.update(500, "A7EF", "game", True, round_active=True)
        self.assertEqual(1, backend.polls)
        display.update(510, "A7EF", "locked", False)
        self.assertIsNone(display.refresh.fault)
        display.update(511, "A7EF", "locked", False)
        self.assertEqual(2, len(backend.frames))
        self.assertIn("Link: Getrennt", backend.frames[1])
        self.assertIn("Modus: Gesperrt", backend.frames[1])

    def test_busy_before_start_also_times_out_across_tick_wrap(self):
        refresh = RefreshGate(lambda a, b: (a - b) % 4096, 100)
        refresh.request(("Snapshot", "Link: Getrennt"))
        self.assertIsNone(refresh.step(4050, busy=True))
        self.assertIsNone(refresh.step(53, busy=True))
        self.assertEqual(("timeout",), refresh.step(54, busy=True))
        self.assertEqual("preflight_timeout", refresh.fault)
        self.assertIsNone(refresh.step(55, busy=False))
        self.assertIsNone(refresh.confirmed)

    def test_timeout_keeps_last_confirmed_frame_and_does_not_retry(self):
        refresh = RefreshGate(lambda a, b: a - b, 100)
        offline = ("Snapshot", "Link: Getrennt")
        online = ("Snapshot", "Link: Verbunden")
        refresh.request(offline)
        self.assertEqual(("start", offline), refresh.step(0, busy=False))
        refresh.transfer_started(0, offline)
        self.assertEqual(("confirmed", offline), refresh.step(5, busy=False))
        refresh.request(online)
        refresh.transfer_started(10, online)
        self.assertEqual(("timeout",), refresh.step(110, busy=True))
        self.assertIsNone(refresh.step(111, busy=False))
        self.assertEqual(offline, refresh.confirmed)

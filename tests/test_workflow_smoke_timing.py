"""Offline regression tests for the real HTTPS copy smoke's queue boundary."""
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import Mock

from bs4 import BeautifulSoup

from tools.workflow_smoke_timing import wait_for_initial_claim


class WorkflowSmokeTimingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 5, 9, 0, 0, 250000, tzinfo=timezone.utc)
        self.sleep = Mock()

    def row(self, ready, deadline=120):
        schedule = "" if ready is None else (
            f'<time data-next-attempt datetime="{(self.now + timedelta(seconds=ready)).isoformat()}"></time>'
        )
        end = (self.now + timedelta(seconds=deadline)).isoformat()
        return BeautifulSoup(
            f'<li data-delivery-state="peer_queued">{schedule}'
            f'<time data-window-deadline datetime="{end}"></time></li>', "html.parser",
        ).li

    def test_waits_until_integer_claim_boundary(self):
        wait_for_initial_claim(self.row(0.75), clock=lambda: self.now, sleep=self.sleep)
        self.sleep.assert_called_once_with(0.75)

    def test_already_eligible_needs_no_sleep(self):
        for ready in (None, 0, -0.25):
            with self.subTest(ready=ready):
                wait_for_initial_claim(self.row(ready), clock=lambda: self.now, sleep=self.sleep)
        self.sleep.assert_not_called()

    def test_future_or_expired_schedule_fails_without_retry(self):
        for ready, deadline in ((1.01, 120), (0.75, 0.75), (0.75, 0.5)):
            with self.subTest(ready=ready, deadline=deadline):
                with self.assertRaisesRegex(AssertionError, "Unexpected initial copy queue schedule"):
                    wait_for_initial_claim(self.row(ready, deadline), clock=lambda: self.now, sleep=self.sleep)
        self.sleep.assert_not_called()

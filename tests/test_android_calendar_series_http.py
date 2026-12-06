"""Finite calendar recurrence import and CalDAV publication with synthetic Android rows."""
import unittest

from tests import test_android_sync_preview_http as fixture

event, payload = fixture.event, fixture.payload


class AndroidCalendarSeriesTests(unittest.TestCase):
    def setUp(self):
        self.reviewed = fixture.AndroidImportReviewHttpTests()
        self.addCleanup(self.reviewed.doCleanups)
        self.reviewed.setUp()

    def test_calendar_series_keeps_skipped_occurrence_and_single_caldav_resource(self):
        from datetime import datetime, timezone

        collections, path, report, client, auth = self.reviewed._dav_import_fixture()
        initial = event(start="2026-03-29", end="2026-03-30", timezone="UTC",
                        series={"rrule": "FREQ=WEEKLY;COUNT=4", "exdates": ["2026-04-05"]})
        body = payload([initial], office="own-phone")
        _, before = report()
        preview = self.reviewed.review("calendar", body)
        self.assertEqual(200, preview.status_code)
        self.assertEqual([], collections.events.events("owner", "own-phone"))
        changed = payload([{**initial, "series": {**initial["series"], "exdates": []}}], office="own-phone")
        self.assertEqual(409, self.reviewed.commit_calendar(changed, preview.json["review"]).status_code)
        self.assertEqual({"created": 1, "unchanged": 0}, self.reviewed.commit_calendar(body, preview.json["review"]).json)
        item, = collections.events.events("owner", "own-phone")
        self.assertEqual("FREQ=WEEKLY;INTERVAL=1;COUNT=4", item["recurrence"]["rrule"])
        expected_url = f'{path}{item["event_id"]}.ics'
        ics = client.get(expected_url, headers=auth).data
        self.assertIn(b"DTSTART;VALUE=DATE:20260329", ics)
        self.assertIn(b"DTEND;VALUE=DATE:20260330", ics)
        self.assertIn(b"EXDATE;VALUE=DATE:20260405", ics)
        self.assertIn(b"RRULE:FREQ=WEEKLY;INTERVAL=1;COUNT=4", ics)
        lower, upper = [datetime(2026, m, d, tzinfo=timezone.utc) for m, d in ((3, 29), (5, 1))]
        days = [row["start"][:10] for row in collections.events.occurrences("owner", lower, upper, "own-phone")]
        self.assertEqual(["2026-03-29", "2026-04-12", "2026-04-19"], days)
        hrefs, after = report(before)
        self.assertEqual([expected_url], hrefs)
        self.assertEqual({"created": 0, "unchanged": 1},
                         self.reviewed.commit_calendar(body, self.reviewed.review("calendar", body).json["review"]).json)
        self.assertEqual(([], after), report(after))
        self.assertEqual("unavailable", self.reviewed._compare("calendar", body).json["rows"][0]["state"])
        self.assertEqual(422, self.reviewed._calendar_edit(body).status_code)
        self.assertEqual(422, self.reviewed._calendar_export("review", body).status_code)

    def test_calendar_series_rejects_ambiguous_shape_and_wrong_exclusion(self):
        initial = event(timezone="UTC", series={"rrule": "FREQ=WEEKLY;COUNT=3", "exdates": []})
        for altered in (
            {**initial, "timezone": "Europe/Berlin"},
            {**initial, "end": "2026-05-01"},
            {**initial, "series": {"rrule": "FREQ=WEEKLY;COUNT=3;BYDAY=MO,WE", "exdates": []}},
            {**initial, "series": {"rrule": "FREQ=WEEKLY;COUNT=3", "exdates": ["2026-04-06"]}},
            {**initial, "series": {"rrule": "FREQ=WEEKLY", "exdates": []}},
            {**initial, "series": {"rrule": "FREQ=WEEKLY;COUNT=3", "exdates": [], "overrides": []}},
            {**initial, "series": {"rrule": "FREQ=WEEKLY;COUNT=3", "exdates": ["2026-04-05", "2026-04-05"]}},
        ):
            with self.subTest(altered=altered):
                self.assertEqual(422, self.reviewed.review("calendar", payload([altered], office="default")).status_code)

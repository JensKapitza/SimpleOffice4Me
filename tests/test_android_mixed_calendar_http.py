"""Reconcile conflict-free Android/Office mutations in separate confirmations."""

from tests import test_android_sync_preview_http as base


class AndroidMixedCalendarHttpTests(base.AndroidImportReviewHttpFixture):
    def test_calendar_mixed_title_then_time(self):
        collections, _, report, _, _ = self._dav_import_fixture()
        first = base.event(all_day=False, timezone="UTC", start="2026-03-29T09:00:00Z", end="2026-03-29T10:00:00Z")
        initial = base.payload([first], office="own-phone")
        self.assertEqual(200, self.commit_calendar(initial, self.review("calendar", initial).json["review"]).status_code)
        item, = collections.events.events("owner", "own-phone")
        start, end = "2026-03-29T11:00:00Z", "2026-03-29T12:00:00Z"
        collections.events.update(item["event_id"], item["title"], item["reason"], start, end, "",
                                  "owner", "private", "", [], "own-phone", {"timezone": "UTC"})
        _, dav_before = report()
        changed = {**first, "title": "Phone title"}
        body = base.payload([changed], office="own-phone")
        self.assertEqual("merge", self._compare("calendar", body).json["rows"][0]["state"])
        before = collections.events.path.read_bytes()
        preview = self._calendar_edit(body)
        self.assertEqual(200, preview.status_code, preview.json)
        self.assertEqual(["title"], preview.json["fields"])
        self.assertEqual(before, collections.events.path.read_bytes())
        self.assertEqual(409, self._calendar_edit(base.payload([{**changed, "title": "Other title"}], office="own-phone"), preview.json["review"]).status_code)
        self.assertEqual(before, collections.events.path.read_bytes())
        confirmed = self._calendar_edit(body, preview.json["review"])
        self.assertEqual(200, confirmed.status_code, confirmed.json)
        written, = collections.events.events("owner", "own-phone")
        self.assertEqual((item["event_id"], "Phone title", start, end),
                         tuple(written[k] for k in ("event_id", "title", "start", "end")))
        urls, dav_after = report(dav_before)
        self.assertEqual(1, len(urls))
        self.assertEqual("export", self._compare("calendar", body).json["rows"][0]["state"])
        review = self._calendar_export("review", body)
        self.assertEqual(200, review.status_code, review.json)
        self.assertEqual({"start": start, "end": end}, review.json["changes"])
        auth = {"batch": body, "review": review.json["review"]}
        self.assertEqual(200, self._calendar_export("authorize", auth).status_code)
        self.assertEqual(409, self._calendar_export("acknowledge", {**auth, "observed": changed}).status_code)
        observed = {**changed, "start": start, "end": end}
        self.assertEqual(200, self._calendar_export("acknowledge", {**auth, "observed": observed}).status_code)
        self.assertEqual("in-sync", self._compare("calendar", base.payload([observed], office="own-phone")).json["rows"][0]["state"])
        self.assertEqual(([], dav_after), report(dav_after))

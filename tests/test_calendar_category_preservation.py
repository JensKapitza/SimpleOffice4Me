"""Synthetic web edit preserves existing categories if the form omits them."""
from datetime import date
from unittest.mock import patch

from app import app
from app.calendar_collections import CalendarCollections
from app.calendar_store import CalendarStore
from app.contact_store import ContactStore
from app.project_store import ProjectStore
from tests.http_api_fixture import PublicHttpTestCase

URL = "/documents/calendar"


class CalendarCategoryPreservationTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        root = app.config["DOCUMENT_ROOT"]
        self.calendar = CalendarStore(root)
        contact = ContactStore(root).upsert({"display_name": "Synthetic contact"}, "owner")
        project = ProjectStore(root).create_project({"title": "Synthetic project"}, "owner")
        day = date.today().isoformat()
        self.tags = [{"name": "Private test", "visibility": "private"},
                     {"name": "Family test", "visibility": "family"},
                     {"name": "External test", "visibility": "external"}]
        self.event = self.calendar.add("[PRIVAT] Synthetic event", "Exact synthetic original description",
                                       day + "T08:30", day + "T09:30", contact["contact_id"], "owner",
                                       tags=self.tags, metadata={"project_id": project["project_id"]})

    def _values(self, **extra):
        return {key: self.event[key] or "" for key in ("title", "reason", "start", "end", "contact_id", "visibility", "public_notice")} | extra

    def _post(self, **extra):
        return self.client.post(URL + "/" + self.event["event_id"], data=self._values(**extra),
                                headers=self._csrf_headers(self.client, URL))

    def _assert_identity(self, saved):
        keys = ("event_id", "title", "reason", "start", "end", "contact_id", "project_id", "calendar_id", "owner")
        self.assertEqual({key: self.event[key] for key in keys}, {key: saved[key] for key in keys})

    def test_existing_form_omits_categories_preserves_exact_tags_and_original(self):
        page = self.client.get(URL)
        self.assertEqual(200, page.status_code)
        for field in ("private_tags", "family_tags", "external_tags"):
            self.assertNotIn(f'name="{field}"'.encode(), page.data)
        self.assertEqual(302, self._post().status_code)
        saved = self.calendar.get(self.event["event_id"], "owner")
        self._assert_identity(saved)
        self.assertEqual(self.tags, saved["tags"])

    def test_explicit_category_fields_replace_then_clear_as_before(self):
        self.assertEqual(302, self._post(private_tags="Replacement", family_tags="Family replacement", external_tags="").status_code)
        saved = self.calendar.get(self.event["event_id"], "owner")
        self._assert_identity(saved)
        self.assertEqual([{"name": "Replacement", "visibility": "private"},
                          {"name": "Family replacement", "visibility": "family"}], saved["tags"])
        self.assertEqual(302, self._post(private_tags="", family_tags="", external_tags="").status_code)
        saved = self.calendar.get(self.event["event_id"], "owner")
        self._assert_identity(saved)
        self.assertEqual([], saved["tags"])

    def test_omitted_categories_use_latest_locked_value_not_route_snapshot(self):
        latest = [{"name": "Concurrent category", "visibility": "private"}]
        original_update = CalendarStore.update
        calls = []

        def intervene(store, *args, **kwargs):
            calls.append(True)
            # The edit route has already read its earlier event snapshot. Use a
            # genuine separate authorized store write, then the original edit.
            event = self.event
            original_update(store, event["event_id"], event["title"], event["reason"], event["start"], event["end"],
                            event["contact_id"], "owner", event["visibility"], event["public_notice"], latest)
            return original_update(store, *args, **kwargs)

        with patch.object(CalendarStore, "update", intervene):
            self.assertEqual(302, self._post().status_code)
        self.assertEqual([True], calls)
        saved = self.calendar.get(self.event["event_id"], "owner")
        self._assert_identity(saved)
        self.assertEqual(latest, saved["tags"])

    def test_read_only_actor_cannot_change_existing_categories(self):
        reader = app.test_client()
        self._register(self.client, "reader")
        self._login(reader, "reader")
        CalendarCollections(app.config["DOCUMENT_ROOT"]).update_sharing("default", {"reader": "read"}, "owner")
        self.calendar.share(self.event["event_id"], {"reader": "read"}, "owner")
        before = self.calendar.path.read_bytes()
        response = reader.post(URL + "/" + self.event["event_id"],
                               data=self._values(private_tags="Unauthorized replacement"),
                               headers=self._csrf_headers(reader, URL))
        self.assertEqual(302, response.status_code)
        self.assertEqual(before, self.calendar.path.read_bytes())

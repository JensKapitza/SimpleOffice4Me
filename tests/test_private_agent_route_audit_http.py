"""Private agent HTTP audit records contain no caller-controlled route arguments."""
import json
from unittest.mock import patch

from bs4 import BeautifulSoup

from app import app, db
from tests.http_api_fixture import PublicHttpTestCase


class PrivateAgentRouteAuditHttpTests(PublicHttpTestCase):
    def events(self):
        with app.app_context():
            rows = db.get_db().execute("SELECT actor_name,action,target_type,target_id,outcome,detail FROM security_event ORDER BY id").fetchall()
            return [(dict(row), json.loads(row["detail"])) for row in rows]

    def test_private_malformed_routes_are_neutral_in_normal_csrf_and_early_rejections(self):
        marker = "synthetic-private-route-marker"
        paths = (
            (f"/chat/agents/{marker}", "chat.agent_profile_edit", 4096),
            (f"/chat/agents/{marker}/remove", "chat.agent_profile_remove", 4096),
            (f"/chat/agents/{marker}/local-turn", "chat.agent_local_first_turn", 16 * 1024),
            (f"/chat/agent-schedules/{marker}", "chat.agent_schedule_edit", 16 * 1024),
            (f"/chat/agent-schedules/{marker}/{marker}-action", "chat.agent_schedule_action", 4096),
            (f"/chat/agent-schedules/repeat/{marker}-kind/{marker}-source", "chat.agent_schedule_repeat", 4096),
        )
        csrf = self._csrf_headers(self.client, "/chat/agents")
        for path, endpoint, cap in paths:
            with self.subTest(endpoint=endpoint):
                self.assertEqual(404, self.client.post(path, data={"probe": "synthetic"}, headers=csrf).status_code)
                self.assertEqual(403, self.client.post(path, data={"probe": "synthetic"}).status_code)
                with patch.object(app.request_class, "_load_form_data", side_effect=AssertionError("early rejection must not parse")):
                    rejected = self.client.post(path, data=b"probe=" + b"x" * cap, content_type="application/x-www-form-urlencoded")
                    self.assertEqual(413, rejected.status_code)
                records = [(row, detail) for row, detail in self.events() if detail.get("endpoint") == endpoint]
                self.assertEqual({404, 403, 413}, {detail["status"] for _, detail in records})
                for row, detail in records:
                    self.assertEqual("owner", row["actor_name"])
                    self.assertEqual("endpoint:chat", row["target_type"])
                    self.assertEqual(endpoint, row["target_id"])
                    self.assertIn(row["outcome"], {"failed", "denied"})
                    self.assertEqual("POST", detail["method"])
                    self.assertTrue(detail["route"].startswith("/chat/"))
                    self.assertIn("<", detail["route"])
                    self.assertEqual({}, detail["route_values"])
                    self.assertEqual([], detail["form_fields"])
                    self.assertEqual([], detail["file_fields"])
                    self.assertNotIn(marker, json.dumps(row))
        with app.app_context():
            conn = db.get_db()
            for table in ("agent_profile_draft", "private_agent_thread", "private_agent_schedule_draft"):
                self.assertEqual(0, conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0])

    def test_successful_private_mutations_keep_endpoint_metadata_not_identifiers(self):
        csrf = self._csrf_headers(self.client, "/chat/agents")
        profile = {"name": "Synthetic profile", "role": "assistant", "provider": "local", "model": ""}
        self.assertEqual(303, self.client.post("/chat/agents", data=profile, headers=csrf).status_code)
        with app.app_context():
            profile_id, = db.get_db().execute("SELECT profile_id FROM agent_profile_draft").fetchone()
        edit_path = "/chat/agents/" + profile_id
        edit_page = self.client.get(edit_path)
        self.assertEqual(200, edit_page.status_code)
        revision_input = BeautifulSoup(edit_page.data, "html.parser").select_one("input[name=revision]")
        self.assertIsNotNone(revision_input)
        revision = revision_input["value"]
        self.assertTrue(revision)
        self.assertEqual(303, self.client.post(edit_path,
                         data={**profile, "name": "Changed synthetic profile", "revision": revision}, headers=csrf).status_code)
        form = {"profile_id": profile_id, "title": "Synthetic draft", "prompt": "Synthetic request",
                "recurrence": "daily", "every_minutes": "10", "local_time": "08:00", "timezone": "Europe/Berlin"}
        self.assertEqual(303, self.client.post("/chat/agent-schedules", data=form, headers=csrf).status_code)
        with app.app_context():
            draft_id, = db.get_db().execute("SELECT draft_id FROM private_agent_schedule_draft").fetchone()
        self.assertEqual(303, self.client.post("/chat/agent-schedules/" + draft_id + "/pause",
                         data={"revision": "1"}, headers=csrf).status_code)
        endpoints = {"chat.agent_profiles", "chat.agent_profile_edit", "chat.agent_schedule_drafts", "chat.agent_schedule_action"}
        rows = [(row, detail) for row, detail in self.events() if detail.get("endpoint") in endpoints and detail["status"] == 303]
        self.assertEqual(endpoints, {detail["endpoint"] for _, detail in rows})
        for row, detail in rows:
            self.assertEqual("owner", row["actor_name"])
            self.assertEqual("success", row["outcome"])
            self.assertEqual(detail["endpoint"], row["target_id"])
            self.assertEqual({}, detail["route_values"])
            self.assertEqual([], detail["form_fields"])
            self.assertNotIn(profile_id, json.dumps(row))
            self.assertNotIn(draft_id, json.dumps(row))

    def test_ordinary_project_route_and_field_metadata_remain_visible(self):
        # A nonexistent synthetic project cannot be modified; ordinary audit still
        # records its contextual route value and permitted form field name.
        identifier = "synthetic-ordinary-project"
        result = self.client.post("/documents/projects/" + identifier,
                                  data={"title": "Synthetic", "password": "not-a-real-secret"},
                                  headers=self._csrf_headers(self.client, "/chat/agents"))
        self.assertIn(result.status_code, (302, 400, 404))
        rows = [(row, detail) for row, detail in self.events() if detail.get("endpoint") == "documents.project_detail"]
        row, detail = rows[-1]
        self.assertEqual("owner", row["actor_name"])
        self.assertEqual("project", row["target_type"])
        self.assertEqual(identifier, row["target_id"])
        self.assertEqual(identifier, detail["route_values"]["project_id"])
        self.assertIn("title", detail["form_fields"])
        self.assertNotIn("password", detail["form_fields"])
        self.assertNotIn("not-a-real-secret", json.dumps(row))

"""Dashboard links to existing Piper installation status without side effects."""
import json
from pathlib import Path
import time
from unittest.mock import patch

from bs4 import BeautifulSoup
from app import app, optional_local_setup as optional
from tests.http_api_fixture import PublicHttpTestCase

SETUP = "/setup/optional"
DASHBOARD = "/documents/dashboard"


def document(response):
    return BeautifulSoup(response.data, "html.parser")


class PiperDashboardStatusTests(PublicHttpTestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(app.config["DOCUMENT_ROOT"])

    def action(self, client, name, **form):
        form["_csrf_token"] = self._csrf_headers(client, SETUP)["X-CSRF-Token"]
        return client.post(SETUP + name, data=form)

    def test_dashboard_shows_piper_job_without_confusing_engine_or_voice(self):
        member = app.test_client()
        self._register(self.client, "piper-dashboard-family")
        self._login(member, "piper-dashboard-family")
        self.assertEqual(303, self.action(member, "/preference", action="skip").status_code)
        path = optional._job_file(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        for language, state, expected, label in (
            ("de", "queued", "queued", "Piper-Einrichtung"),
            ("de", "downloading", "downloading", "Piper-Einrichtung"),
            ("en", "cancelling", "cancelling", "Piper setup"),
            ("en", "cancelled", "cancelled", "Piper setup"),
            ("de", "failed", "failed", "Piper-Einrichtung"),
            ("en", "ready", "failed", "Piper setup"),
        ):
            with self.subTest(language=language,state=state):
                path.write_text(json.dumps({"piper-engine": {"state":state, "started":time.time(),
                    "id":"private-job-id", "progress":{"file":"/private/server/path"}}}))
                with member.session_transaction() as session:
                    session["simpleoffice_language"] = language
                with patch.object(optional, "piper_engine_available", return_value=False), \
                     patch.object(optional._WORKERS, "submit", side_effect=AssertionError("GET must not schedule")):
                    view = member.get(DASHBOARD)
                self.assertEqual(200,view.status_code)
                card = document(view).select_one("#optional-setup-dashboard")
                summary = card.select_one("#dashboard-piper-install")
                self.assertIsNotNone(summary)
                self.assertIn(label,summary.get_text(" ",strip=True))
                self.assertEqual(expected,summary.select_one("[data-optional-status]")["data-optional-status"])
                self.assertEqual(SETUP+"#piper-engine",summary.select_one("a")["href"])
                self.assertIsNone(summary.select_one("form"))
                self.assertNotIn("private-job-id",card.get_text(" ",strip=True))
                self.assertNotIn("/private/server/path",card.get_text(" ",strip=True))
        path.write_text(json.dumps({"piper-engine": {"state":"downloading", "started":time.time()}}))
        with patch.object(optional, "piper_engine_available", return_value=False):
            normal_card = document(self.client.get(DASHBOARD)).select_one("#optional-setup-dashboard")
            self.assertIsNone(normal_card.select_one('[data-optional-status="engine-missing"]'))
            self.assertIsNotNone(normal_card.select_one('#dashboard-piper-install [data-optional-status="downloading"]'))
        with patch.object(optional, "piper_engine_available", return_value=True):
            view = member.get(DASHBOARD)
            self.assertIsNone(document(view).select_one("#dashboard-piper-install"))


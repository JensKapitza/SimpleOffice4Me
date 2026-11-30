"""Start from the existing project tasks page and confirm the private lot workflow."""

from bs4 import BeautifulSoup
from flask import url_for

from app import app
from app.object_store import ObjectStore
from app.project_store import ProjectStore
from app.todo_store import TodoStore
from tests.http_api_fixture import PublicHttpTestCase


class LotLaborHttpTests(PublicHttpTestCase):
    path = "/library/lots/labor"

    def test_existing_time_entry_uses_review_then_private_history(self):
        root = app.config["DOCUMENT_ROOT"]
        project = ProjectStore(root).create_project({"title": "Sortieren"}, "owner")["project_id"]
        todo = TodoStore(root)
        task = todo.add("Vorsortieren", "owner", {"project_id": project})["id"]
        entry = todo.book_time(task, 60, "Keine Kopie dieser Notiz", "owner", "2026-11-30")
        lot = ObjectStore(root).create({"name": "Palette HTTP", "type": "item"}, "owner")["object_id"]
        with app.test_request_context():
            source_path = url_for("documents.project_tasks", project_id=project)
        source = self.client.get(source_path)
        self.assertEqual(200, source.status_code)
        link = BeautifulSoup(source.data, "html.parser").select_one("[data-lot-labor-time]")
        self.assertIsNotNone(link)
        self.assertIn(entry["entry_id"], link["href"])
        page = self.client.get(link["href"] + "&q=Palette")
        self.assertEqual(200, page.status_code)
        self.assertIn(b"Palette HTTP", page.data)
        fields = {"project": project, "task": task, "entry": entry["entry_id"], "lot": lot, "rate": "30"}
        headers = self._csrf_headers(self.client, self.path)
        preview = self.client.post(self.path + "/review", data=fields, headers=headers)
        self.assertEqual(200, preview.status_code)
        self.assertIn(b"30,00", preview.data)
        self.assertIn("no-store", preview.headers["Cache-Control"])
        pending = self.client.get(self.path, query_string={"lot": lot})
        self.assertNotIn(b"30,00", pending.data)
        self.assertEqual(303, self.confirm(preview, headers).status_code)
        self.assertEqual(303, self.confirm(preview, headers).status_code)
        history = self.client.get(self.path, query_string={"lot": lot})
        self.assertIn(b"30,00", history.data)
        self.assertNotIn(b"Keine Kopie", history.data)
        todo.update(task, {"time_entries": [{**entry, "minutes": 45}]}, "owner")
        correction = self.client.post(self.path + "/review", headers=headers, data={
            "operation": "correct", "entry": entry["entry_id"], "lot": lot,
        })
        self.assertEqual(200, correction.status_code)
        self.assertIn(b"22,50", correction.data)
        self.assertEqual(303, self.confirm(correction, headers).status_code)
        self.assertEqual(303, self.confirm(correction, headers).status_code)
        history = self.client.get(self.path, query_string={"lot": lot}).get_data(as_text=True)
        for label in ("22,50", "ursprünglich 60 Minuten", "−7,50"):
            self.assertIn(label, history)
        self.assertEqual(1, history.count("−7,50"))

    def confirm(self, response, headers):
        token = BeautifulSoup(response.data, "html.parser").select_one('[name="confirmation"]')["value"]
        return self.client.post(self.path + "/confirm", data={"confirmation": token}, headers=headers)

    def test_older_task_time_can_be_selected_from_the_next_page(self):
        root = app.config["DOCUMENT_ROOT"]
        project = ProjectStore(root).create_project({"title": "Sortieren"}, "owner")["project_id"]
        todo = TodoStore(root)
        task = todo.add("Vorsortieren", "owner", {"project_id": project})["id"]
        oldest = todo.book_time(task, 58, "Private work note", "owner", "2026-10-25")
        for _ in range(25):
            todo.book_time(task, 60, "Private work note", "owner", "2026-11-30")
        with app.test_request_context():
            source_path = url_for("documents.project_tasks", project_id=project)
        source = BeautifulSoup(self.client.get(source_path).data, "html.parser")
        link = source.select_one("[data-lot-labor-all-time]")
        self.assertIsNotNone(link)
        first = self.client.get(link["href"])
        self.assertEqual(200, first.status_code)
        self.assertIn("no-store", first.headers["Cache-Control"])
        html = BeautifulSoup(first.data, "html.parser")
        self.assertEqual(25, len(html.select("[data-project-time-entry]")))
        self.assertNotIn(oldest["entry_id"].encode(), first.data)
        self.assertNotIn(b"Private work note", first.data)
        next_page = self.client.get(html.select_one("[data-more-project-time]")["href"])
        self.assertEqual(200, next_page.status_code)
        extra = BeautifulSoup(next_page.data, "html.parser")
        only, = extra.select("[data-project-time-entry]")
        self.assertIn(oldest["entry_id"], only["href"])
        selected = self.client.get(only["href"])
        self.assertEqual(200, selected.status_code)
        self.assertIn(b"58 Minuten", selected.data)
        self.assertEqual(404, self.client.get(link["href"] + "&page=3").status_code)
        private = todo.add("Private task", "someone", {"project_id": project})["id"]
        todo.book_time(private, 101, "", "someone", "2026-11-30")
        self.assertEqual(404, self.client.get(self.path, query_string={"project": project, "task": private}).status_code)

    def test_admin_and_csrf_are_required(self):
        self.assertGreaterEqual(self.client.post(self.path + "/confirm", data={"confirmation": "x"}).status_code, 400)
        self._register(self.client, "labor-viewer")
        viewer = app.test_client()
        self._login(viewer, "labor-viewer")
        self.assertEqual(403, viewer.get(self.path).status_code)
        headers = self._csrf_headers(viewer, "/library")
        self.assertEqual(403, viewer.post(self.path + "/review", headers=headers).status_code)
        self.assertEqual(403, viewer.post(self.path + "/confirm", headers=headers).status_code)

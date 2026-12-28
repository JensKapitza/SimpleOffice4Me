"""Quick-search workspace page: live search markers, preview pane and collections."""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

from bs4 import BeautifulSoup

from app import app, db
from app.todo_store import TodoStore

try:
    from tests.http_api_fixture import PublicHttpTestCase
except ImportError:  # `unittest discover -s tests` puts tests/ on sys.path
    from http_api_fixture import PublicHttpTestCase


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "static" / "js" / "quick_search_workspace.js"
STYLES = ROOT / "static" / "css" / "quick_search.css"


class QuickSearchWorkspaceTests(PublicHttpTestCase):
    def test_workspace_shell_exposes_api_preview_and_collections(self):
        html = self.client.get("/documents/quick-search").get_data(as_text=True)
        for marker in (
            "data-quick-workspace", "data-quick-api=", "data-quick-preview=",
            "data-quick-collection=", "data-quick-collection-scope=", "data-quick-collection-note",
            "data-quick-list", "data-quick-preview", "data-quick-recents",
            "data-quick-preview-feedback", "data-quick-preview-manual",
            "data-quick-favorites", "quick_search_workspace.js", "css/quick_search.css",
        ):
            self.assertIn(marker, html)

    def _collection_scope(self, client):
        response = client.get("/documents/quick-search")
        self.assertEqual(200, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        root = BeautifulSoup(response.data, "html.parser").select_one("[data-quick-workspace]")
        scope = root["data-quick-collection-scope"]
        self.assertRegex(scope, r"^[0-9a-f]{64}$")
        return scope

    def _collection(self, client, scope, refs, status=200):
        response = client.get("/documents/quick-search/collection",
            query_string=[("entry", ref) for ref in refs], headers={"X-Quick-Search-Scope": scope})
        self.assertEqual(status, response.status_code)
        self.assertEqual("private, no-store", response.headers["Cache-Control"])
        self.assertEqual("no-referrer", response.headers["Referrer-Policy"])
        return response.get_json()["items"]

    def test_collection_exact_owner_session_and_revoked_task_visibility(self):
        for name in ("collectionalice", "collectionbob"):
            self._register(self.client, name)
        browser = app.test_client()
        self._login(browser, "collectionalice")
        scope_a = self._collection_scope(browser)
        store = TodoStore(app.config["DOCUMENT_ROOT"])
        private_a = store.add("Private synthetic Alice task", "collectionalice", {})
        private_b = store.add("Private synthetic Bob task", "collectionbob", {})
        group = store.create_list({"name": "Synthetic shared list"}, "collectionbob")
        store.update_list(group["list_id"], {"permissions": {"collectionalice": ["read"]}}, "collectionbob")
        shared = store.add("Synthetic shared task", "collectionbob", {"list_id": group["list_id"]})
        refs = ["task:" + row["id"] for row in (private_a, private_b, shared)]
        found = self._collection(browser, scope_a, refs)
        self.assertEqual([private_a["id"], shared["id"]], [item["ref"] for item in found])
        self.assertTrue(all(set(item) == {"kind", "ref", "label", "url"} for item in found))
        store.update_list(group["list_id"], {"permissions": {}}, "collectionbob")
        found = self._collection(browser, scope_a, refs)
        self.assertEqual([private_a["id"]], [item["ref"] for item in found])

        self.assertIn(browser.post("/auth/logout", headers=self._csrf_headers(browser, "/documents/quick-search")).status_code, {302, 303})
        self._login(browser, "collectionbob")
        scope_b = self._collection_scope(browser)
        self.assertNotEqual(scope_a, scope_b)
        self.assertEqual([], self._collection(browser, scope_a, refs, status=404))
        found = self._collection(browser, scope_b, refs)
        self.assertEqual([private_b["id"], shared["id"]], [item["ref"] for item in found])

        self.assertIn(browser.post("/auth/logout", headers=self._csrf_headers(browser, "/documents/quick-search")).status_code, {302, 303})
        self._login(browser, "collectionalice")
        new_scope_a = self._collection_scope(browser)
        self.assertNotEqual(scope_a, new_scope_a)
        self.assertEqual([], self._collection(browser, scope_a, refs, status=404))
        with app.app_context():
            connection = db.get_db()
            user_id = connection.execute("SELECT id FROM user WHERE username='collectionalice'").fetchone()[0]
            connection.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES(?, 'projects', 0,CURRENT_TIMESTAMP) "
                               "ON CONFLICT(user_id,feature) DO UPDATE SET enabled=0,updated_at=CURRENT_TIMESTAMP", (user_id,))
            connection.commit()
        self.assertEqual([], self._collection(browser, new_scope_a, refs))

    def test_collection_rejects_unsupported_malformed_and_oversized_refs(self):
        scope = self._collection_scope(self.client)
        for ref in ("case:" + "a" * 32, "invoice:" + "a" * 32, "task:synthetic title", "link:https://example.invalid"):
            self.assertEqual([], self._collection(self.client, scope, [ref], status=400))
        self.assertEqual([], self._collection(self.client, scope, ["task:" + "a" * 32] * 29, status=400))
        self.assertEqual([], self._collection(self.client, "0" * 64, ["task:" + "a" * 32], status=404))

    def test_all_type_filters_exist_including_new_kinds(self):
        html = self.client.get("/documents/quick-search?q=test").get_data(as_text=True)
        for kind in ("all", "case", "document", "appointment", "task", "chat", "contact",
                     "project", "object", "invoice", "link"):
            self.assertIn(f'data-quick-filter="{kind}"', html)

    def test_workspace_script_stays_safe_and_abortable(self):
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", script)
        self.assertIn("textContent", script)
        self.assertIn("AbortController", script)
        self.assertIn("setTimeout", script)
        self.assertIn("quicksearch.recent.v1", script)
        self.assertIn("quicksearch.fav.v1", script)
        self.assertIn("window.localStorage.removeItem", script)
        self.assertNotIn("window.localStorage.getItem", script)
        self.assertNotIn("window.localStorage.setItem", script)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend tests")
    def test_preview_copy_frontend(self):
        result = subprocess.run(
            [shutil.which("node"), "--test", str(ROOT / "tests" / "quick_search_preview.test.cjs")],
            capture_output=True, text=True, timeout=30, check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)

    def test_workspace_styles_keep_touch_targets_and_active_state(self):
        css = STYLES.read_text(encoding="utf-8")
        self.assertIn(".quick-card-active", css)
        self.assertIn("min-height:44px", css.replace(" ", ""))
        self.assertIn("position:sticky", css.replace(" ", ""))


if __name__ == "__main__":
    unittest.main()

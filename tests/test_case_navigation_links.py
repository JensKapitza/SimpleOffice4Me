"""Existing private case/tag view is directly reachable from real application navigation."""
from io import BytesIO
import os
import unittest
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from app import app
from app.db import get_db
from app.document_cases import DocumentCases
from app.document_store import DocumentStore
from tests.http_api_fixture import PublicHttpTestCase
from tests.test_inventory_work_hub_browser import app_origin

OVERVIEW = "/documents/case-files"
CLOUD = OVERVIEW + "#case-tag-heading"
LABELS = {
    "de": ("Aktenübersicht", "Tag-Wolke", "Alle Funktionen", "Verwaltung", "Passende Dokumente"),
    "en": ("Case overview", "Tag cloud", "All features", "Administration", "Matching documents"),
}


class CaseNavigationLinksTests(PublicHttpTestCase):
    def _fixture(self):
        store = DocumentStore(app.config["DOCUMENT_ROOT"])
        docs = []
        for name, tag, data in (
            ("Visible-first.txt", ["ScopedTag"], b"visible first"),
            ("Visible-other.txt", ["OtherTag"], b"visible other"),
            ("Hidden-source.txt", ["ScopedTag", "HiddenTag"], b"hidden original"),
        ):
            doc = store.import_upload(BytesIO(data), name, "owner")
            store.set_tags(doc["document_id"], tag, "owner")
            docs.append(doc)
        created = self.client.post(OVERVIEW, data={"title": "Owner synthetic case"},
                                   headers=self._csrf_headers(self.client, OVERVIEW))
        self.assertEqual(303, created.status_code)
        case = created.location
        self.assertEqual(303, self.client.post(case + "/documents", data={
            "action": "add", "document_ids": [doc["document_id"] for doc in docs],
        }, headers=self._csrf_headers(self.client, case)).status_code)
        self._register(self.client, "other")
        other = app.test_client()
        self._login(other, "other")
        created = other.post(OVERVIEW, data={"title": "Foreign synthetic case"},
                             headers=self._csrf_headers(other, OVERVIEW))
        self.assertEqual(303, created.status_code)
        store.update_metadata(docs[2]["document_id"], attributes={"chat_attachment": {
            "visibility": "chat", "allowed_local_users": ["other"],
        }}, author="owner")
        with app.app_context():
            db = get_db()
            owner = db.execute("SELECT id FROM user WHERE username='owner'").fetchone()["id"]
            namespace = db.execute("SELECT namespace FROM document_case_identity WHERE id=1").fetchone()["namespace"]
            db.execute("UPDATE user SET is_admin=0 WHERE id=?", (owner,))
            db.commit()
        cases = DocumentCases(store.root, f"{namespace}:user:{owner}")
        snapshot = (cases.path.read_bytes(), {
            doc["document_id"]: (store.root / doc["last_path"]).read_bytes() for doc in docs
        })
        return store, cases, snapshot, docs, case, created.location, other

    def _unchanged(self, store, cases, snapshot, docs):
        self.assertEqual(snapshot[0], cases.path.read_bytes())
        self.assertEqual(snapshot[1], {
            doc["document_id"]: (store.root / store.get_document(doc["document_id"])["last_path"]).read_bytes()
            for doc in docs
        })

    def _language(self, lang):
        with self.client.session_transaction() as state:
            state["simpleoffice_language"] = lang

    def _revoke(self):
        with app.app_context():
            db = get_db()
            owner = db.execute("SELECT id FROM user WHERE username='owner'").fetchone()["id"]
            db.execute("INSERT INTO user_permission(user_id,feature,enabled,updated_at) VALUES (?,?,0,CURRENT_TIMESTAMP)",
                       (owner, "documents"))
            db.commit()

    def _page(self, path, client=None):
        response = (client or self.client).get(path)
        self.assertEqual(200, response.status_code)
        return BeautifulSoup(response.data, "html.parser")

    def _link(self, parent, target, label):
        found = parent.find("a", href=target, string=label)
        self.assertIsNotNone(found, f"Missing {label} link to {target}")
        return found

    def test_direct_entry_links_and_current_scope(self):
        store, cases, snapshot, docs, case, foreign, other = self._fixture()
        for lang, (overview, cloud, features, _, _) in LABELS.items():
            with self.subTest(lang=lang):
                self._language(lang)
                for path in ("/documents/dashboard", "/documents/"):
                    dom = self._page(path)
                    self._link(dom.select_one("main"), OVERVIEW, overview)
                    self._link(dom.select_one("main"), CLOUD, cloud)
                    self._link(dom.select_one('ul[aria-labelledby="nav-documents"]'), OVERVIEW, overview)
                    self._link(dom.select_one('ul[aria-labelledby="nav-admin"]'), CLOUD, cloud)
                index = self._page("/funktionen")
                self._link(index.select_one("main"), OVERVIEW, overview)
                self._link(index.select_one("main"), CLOUD, cloud)
                page = self._page(OVERVIEW)
                self.assertEqual(1, len(page.select("#case-tag-heading")))
                self.assertEqual(1, len(page.select("#case-matching-documents")))
                self.assertEqual(["OtherTag · 1", "ScopedTag · 1"], sorted(
                    a.get_text(" ", strip=True) for a in page.select("[data-case-tag]")))
                tag = next(a for a in page.select("[data-case-tag]") if "ScopedTag" in a.get_text())
                self.assertEqual("case-matching-documents", urlsplit(tag["href"]).fragment)
                filtered = self._page(tag["href"])
                rows = filtered.select("#case-matching-document-list a")
                self.assertEqual(["inbox/Visible-first.txt"], [a.get_text(strip=True) for a in rows])
                self._link(filtered.select_one("main"), "#case-tag-heading", cloud)
                self._link(filtered.select_one("main"), OVERVIEW, overview)
                self._link(filtered.select_one("main"), "/funktionen", features)
                for dom in (page, filtered, self._page(case)):
                    for secret in ("HiddenTag", "Hidden-source.txt", docs[2]["document_id"], "Foreign synthetic case"):
                        self.assertNotIn(secret, str(dom))
                self.assertEqual(404, self.client.get(foreign).status_code)
                self.assertEqual(404, other.get(case).status_code)
        self._revoke()
        for lang, (overview, cloud, _, _, _) in LABELS.items():
            with self.subTest(revoked=lang):
                self._language(lang)
                index = self._page("/funktionen")
                for label in (overview, cloud):
                    row = next((item for item in index.select("main li") if item.get_text(" ", strip=True).startswith(label)), None)
                    self.assertIsNotNone(row, f"Missing denied index label {label}")
                    self.assertIsNone(row.find("a"))
                    self.assertIn("No access" if lang == "en" else "Kein Zugriff", row.get_text(" ", strip=True))
                for path in (OVERVIEW, OVERVIEW + "?tag=scopedtag", case):
                    denied = self.client.get(path)
                    self.assertEqual(403, denied.status_code)
                    for secret in ("HiddenTag", "ScopedTag", "Owner synthetic case", "Foreign synthetic case"):
                        self.assertNotIn(secret.encode(), denied.data)
                self.assertFalse(index.select(f'nav a[href="{OVERVIEW}"], nav a[href="{CLOUD}"]'))
        self._unchanged(store, cases, snapshot, docs)

    @unittest.skipUnless(os.getenv("SIMPLEOFFICE_CASE_LINKS_BROWSER") == "1", "Named case links browser gate")
    def test_management_tag_cloud_and_case_keyboard_navigation_de_en(self):
        from playwright.sync_api import expect, sync_playwright
        store, cases, snapshot, docs, case, foreign, other = self._fixture()
        cookie_name = app.config["SESSION_COOKIE_NAME"]
        with app_origin(drain_requests=True) as origin, sync_playwright() as runtime:
            browser = runtime.chromium.launch(executable_path=os.getenv("SIMPLEOFFICE_CHROMIUM_EXECUTABLE_PATH") or None)
            try:
                for lang, width in (("de", 390), ("en", 1280)):
                    with self.subTest(lang=lang, width=width):
                        self._language(lang)
                        cookie = self.client.get_cookie(cookie_name)
                        with browser.new_context(viewport={"width": width, "height": 850}, service_workers="block") as session:
                            session.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                            session.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                            page = session.new_page()
                            posts = []
                            page.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
                            self._browser_walk(page, expect, origin, lang, case)
                            # Force the native fragment change and the subsequent focus
                            # move into the same task, before hashchange is dispatched.
                            self.assertEqual(200, page.goto(origin + OVERVIEW).status)
                            tag = page.locator("[data-case-tag]").filter(has_text="ScopedTag")
                            expect(tag).to_be_visible()
                            page.evaluate("""() => new Promise(resolve => {
                                window.addEventListener("hashchange", () => resolve(), {once: true});
                                window.location.hash = "case-tag-heading";
                                document.querySelector('[data-case-tag][href*="tag=scopedtag"]').focus();
                            })""")
                            expect(tag).to_be_focused()
                            page.keyboard.press("Enter")
                            expect(page).to_have_url(origin + OVERVIEW + "?tag=scopedtag#case-matching-documents")
                            self.assertEqual([], posts)
                            self.assertEqual(404, page.goto(origin + foreign).status)
                            expect(page.locator("body")).not_to_contain_text("Foreign synthetic case")
                self._revoke()
                with browser.new_context(viewport={"width": 390, "height": 850}, service_workers="block") as session:
                    session.route("**/*", lambda route: route.continue_() if route.request.url.startswith(origin + "/") else route.abort())
                    cookie = self.client.get_cookie(cookie_name)
                    session.add_cookies([{"name": cookie_name, "value": cookie.value, "url": origin}])
                    page = session.new_page()
                    self.assertEqual(200, page.goto(origin + "/funktionen").status)
                    expect(page.locator('a[href="'+CLOUD+'"]')).to_have_count(0)
                    self.assertEqual(403, page.goto(origin + OVERVIEW + "?tag=scopedtag").status)
                    expect(page.locator("body")).not_to_contain_text("ScopedTag")
            finally:
                browser.close()
        self._unchanged(store, cases, snapshot, docs)

    def _browser_walk(self, page, expect, origin, lang, case):
        overview, cloud, features, management, matching = LABELS[lang]
        self.assertEqual(200, page.goto(origin + "/documents/dashboard").status)
        expect(page.locator("html")).to_have_attribute("lang", lang)
        toggler = page.locator("button.navbar-toggler")
        if toggler.is_visible():
            toggler.focus()
            page.keyboard.press("Enter")
        menu = page.locator("#nav-admin")
        expect(menu).to_be_visible()
        menu.focus()
        page.keyboard.press("Enter")
        tag_link = page.locator('ul[aria-labelledby="nav-admin"]').get_by_role("link", name=cloud, exact=True)
        expect(tag_link).to_be_visible(timeout=1500)
        page.keyboard.press("Tab")
        expect(tag_link).to_be_focused()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + CLOUD)
        expect(page.locator("#case-tag-heading")).to_be_in_viewport()
        tag = page.locator("[data-case-tag]").filter(has_text="ScopedTag")
        expect(tag).to_have_text("ScopedTag · 1")
        tag.focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + OVERVIEW + "?tag=scopedtag#case-matching-documents")
        results = page.locator("#case-matching-documents")
        expect(results).to_have_text(matching)
        expect(results).to_be_in_viewport()
        rows = page.locator("#case-matching-document-list a")
        expect(rows).to_have_count(1)
        expect(rows.first).to_have_text("inbox/Visible-first.txt")
        for secret in ("Hidden-source.txt", "HiddenTag", "Foreign synthetic case"):
            expect(page.locator("main")).not_to_contain_text(secret)
        back = page.locator('main a[href="#case-tag-heading"]').last
        back.focus()
        page.keyboard.press("Enter")
        expect(page.locator("#case-tag-heading")).to_be_in_viewport()
        page.locator("main").get_by_role("link", name=overview, exact=True).focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + OVERVIEW)
        page.locator("main").get_by_role("link", name="Owner synthetic case").focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + case)
        expect(page.locator("[data-case-member]")).to_have_count(2)
        page.locator("main").get_by_role("link", name=features, exact=True).focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + "/funktionen")
        page.locator("main").get_by_role("link", name=overview, exact=True).focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + OVERVIEW)
        page.locator("main").get_by_role("link", name="Documents" if lang == "en" else "Dokumente", exact=True).focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + "/documents/")
        page.locator("main").get_by_role("link", name=overview, exact=True).focus()
        page.keyboard.press("Tab")
        tag_entry = page.locator("main").get_by_role("link", name=cloud, exact=True)
        expect(tag_entry).to_be_focused()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + CLOUD)
        expect(page.locator("#case-tag-heading")).to_be_in_viewport()
        page.locator("main").get_by_role("link", name=features, exact=True).focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + "/funktionen")
        page.locator("main").get_by_role("link", name=cloud, exact=True).focus()
        page.keyboard.press("Enter")
        expect(page).to_have_url(origin + CLOUD)
        expect(page.locator("#case-tag-heading")).to_be_in_viewport()

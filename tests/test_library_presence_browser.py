"""Chromium acceptance with synthetic copy and box labels, no real scanner."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
import os
import re
import threading
import unittest
from unittest.mock import patch

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None
from werkzeug.serving import make_server

from app import app
from app.library.store import LibraryStore
from app.object_store import ObjectStore
from tests.http_api_fixture import PublicHttpTestCase

PRESENCE = "/library/presence"


@contextmanager
def app_origin():
    server = make_server("127.0.0.1", 0, app, threaded=True)
    # Werkzeug normally uses daemon request threads. Join active requests on
    # close before the caller restores app.config or removes its temporary root.
    server.daemon_threads = False
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()


class LibraryBrowserServerLifecycleTests(unittest.TestCase):
    def test_origin_waits_for_active_request_before_cleanup(self):
        started = threading.Event()
        release = threading.Event()
        ready = threading.Event()
        shutdown_done = threading.Event()
        ports = []

        def application(environ, start_response):
            started.set()
            if not release.wait(10):
                raise RuntimeError("fixture request was not released")
            start_response("200 OK", [("Content-Length", "2")])
            return [b"ok"]

        original_factory = make_server

        def capture_server(*args, **kwargs):
            server = original_factory(*args, **kwargs)
            shutdown = server.shutdown

            def signal_shutdown():
                shutdown()
                shutdown_done.set()

            server.shutdown = signal_shutdown
            ports.append(server.server_port)
            return server

        def serve():
            with app_origin():
                ready.set()
                if not started.wait(5):
                    raise RuntimeError("fixture request did not start")

        def request():
            connection = HTTPConnection("127.0.0.1", ports[0], timeout=10)
            try:
                connection.request("GET", "/")
                return connection.getresponse().read()
            finally:
                connection.close()

        # Keep a real HTTP request alive while exiting the context. Shutdown
        # of the accept loop alone is not sufficient to drain request threads.
        with patch(__name__ + ".app", application), patch(
            __name__ + ".make_server", side_effect=capture_server
        ), ThreadPoolExecutor(max_workers=2) as pool:
            host = pool.submit(serve)
            try:
                self.assertTrue(ready.wait(5))
                client = pool.submit(request)
                self.assertTrue(shutdown_done.wait(5))
                with self.assertRaises(TimeoutError):
                    host.result(timeout=0.5)
            finally:
                release.set()
            host.result(timeout=5)
            self.assertEqual(b"ok", client.result(timeout=5))


@unittest.skipUnless(os.getenv("SIMPLEOFFICE_LIBRARY_PRESENCE_BROWSER") == "1", "Chromium library presence gate")
class LibraryPresenceBrowserTests(PublicHttpTestCase):
    def test_mobile_find_resolves_both_isbn_notations(self):
        if sync_playwright is None:
            self.fail("Chromium library presence gate requires Playwright")
        objects = ObjectStore(app.config["DOCUMENT_ROOT"])
        book = objects.create({
            "name": "Mathematical Shore",
            "type": "book",
            "fields": {"isbn": "0-306-40615-2"},
        }, "owner")
        objects.create({
            "name": "Other Edition",
            "type": "book",
            "fields": {"isbn": "9780306406164"},
        }, "owner")

        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 390, "height": 844}, service_workers="block")
                self._open_library(page, origin)
                search_form = page.locator("#library-find-form")
                search = search_form.locator("#library-find")
                expect(search).to_be_visible(timeout=5000)
                expect(search_form.locator('label[for="library-find"]')).to_have_text(re.compile(r"\S"))
                result = page.locator("#library-find-result")
                for isbn in ("9780306406157", "0-306-40615-2", "9780306406156"):
                    with self.subTest(isbn=isbn):
                        search.fill(isbn)
                        with page.expect_response(
                            lambda response: "/library/find?" in response.url and response.request.method == "GET"
                        ) as hit:
                            search.press("Enter")
                        self.assertEqual(200, hit.value.status)
                        if isbn.endswith("6156"):
                            expect(result).to_contain_text(re.compile(r"Kein Buch gefunden|No book found", re.I))
                        else:
                            link = result.get_by_role("link", name="Mathematical Shore", exact=False)
                            expect(link).to_be_visible()
                            self.assertIn(book["object_id"], link.get_attribute("href"))
                            expect(result.get_by_role("link")).to_have_count(1)
                        expect(search).to_be_focused()
            finally:
                browser.close()

    def test_explicit_return_after_a_wrong_box(self):
        if sync_playwright is None:
            self.fail("Chromium library presence gate requires Playwright")
        root = app.config["DOCUMENT_ROOT"]
        objects, library = ObjectStore(root), LibraryStore(root)
        first = objects.create({"name": "Copy A", "type": "book", "identifier": "9780140328721"}, "owner")
        second = objects.create({"name": "Copy B", "type": "book", "identifier": "9780140328721"}, "owner")
        for item, code, title in ((first, "BOX-A", "Kiste A"), (second, "BOX-B", "Kiste B")):
            box = library.create_location(title, "owner", code=code)
            library.assign(item["object_id"], box["location_id"], "owner")
        with app_origin() as origin, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(service_workers="block")
                self._open_presence(page, origin)
                # Exercise the actual responsive layout at a common phone width,
                # then continue the same return flow at that viewport.
                page.set_viewport_size({"width": 390, "height": 844})
                self.assertLessEqual(
                    page.evaluate("document.documentElement.scrollWidth"), 390,
                    "library presence page must not overflow horizontally on mobile",
                )
                expect(page.locator("#copy-take")).to_be_visible()
                expect(page.locator('button[name="action"][value="take"]')).to_be_visible()
                post_requests = []
                page.on("request", lambda req: post_requests.append(req.url)
                        if req.method == "POST" and req.url.endswith(PRESENCE) else None)
                form = self._form(page, "take")
                form.locator('[name="object_id"]').fill(first["object_id"])
                box = form.locator('[name="box_code"]')
                box.fill("BOX-A")
                box.press("Enter")
                expect(box).to_be_focused()
                self.assertEqual([], post_requests)
                self.assertEqual([], library.pending_presence())
                self._submit(page, "take", 200)
                self.assertEqual([first["object_id"]], [row["object_id"] for row in library.pending_presence()])
                history = page.locator('section[aria-labelledby="presence-history-title"]')
                expect(history.locator("li")).to_have_count(1)
                expect(history.locator("li")).to_contain_text("owner")
                self._return(page, first["object_id"], "BOX-B", 409)
                expect(history.locator("li")).to_have_count(1)
                expect(page.locator("main [role=alert]")).to_contain_text("Kiste A")
                expect(self._form(page, "return")).to_contain_text("Copy A")
                self._return(page, first["object_id"], "BOX-A", 200)
                self.assertEqual([], library.pending_presence())
                expect(page.locator('button[name="action"][value="return"]')).to_have_count(0)
                expect(history.locator("li")).to_have_count(2)
                expect(history.locator("li").first).to_contain_text("Kiste A")
                expect(history.locator("li").first).to_contain_text("owner")
                expect(history.locator("li").first.locator("time")).to_be_visible()
            finally:
                browser.close()

    @staticmethod
    def _open_library(page, origin):
        page.goto(origin + "/auth/login")
        username = page.locator('input[name="username"]')
        username.fill("owner")
        page.locator('input[name="password"]').fill("test-only-api-password")
        with page.expect_navigation(wait_until="domcontentloaded"):
            page.locator("form").filter(has=username).locator('button[type="submit"]').click()
        page.goto(origin + "/library")

    @classmethod
    def _open_presence(cls, page, origin):
        cls._open_library(page, origin)
        page.locator('a[href="/library/presence"]').click()
        expect(page.locator("#copy-take")).to_be_visible()

    @staticmethod
    def _form(page, action):
        return page.locator("main form").filter(has=page.locator(f'button[name="action"][value="{action}"]'))

    @staticmethod
    def _submit(page, action, code):
        with page.expect_response(lambda reply: reply.url.endswith(PRESENCE) and reply.request.method == "POST") as hit:
            page.locator(f'button[name="action"][value="{action}"]').click()
        if hit.value.status != code:
            raise AssertionError(f"Expected HTTP {code}, got {hit.value.status}")

    @classmethod
    def _return(cls, page, identifier, box, status):
        form = cls._form(page, "return")
        form.locator('[name="object_id"]').fill(identifier)
        form.locator('[name="box_code"]').fill(box)
        cls._submit(page, "return", status)

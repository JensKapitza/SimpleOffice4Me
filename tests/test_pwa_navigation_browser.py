"""Verify real Chromium service worker navigation after an interrupted preload."""
import importlib.util
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
from threading import Thread
import unittest


@unittest.skipUnless(importlib.util.find_spec("playwright"), "install the optional web-export extra")
class PwaNavigationBrowserTest(unittest.TestCase):
    def test_preload_failure_retries_only_navigation_get_before_offline_shell(self):
        from playwright.sync_api import Error, sync_playwright

        static = Path(__file__).resolve().parents[1] / "static"
        worker = (static / "service-worker.js").read_bytes()
        clock_offline = (static / "offline-clock.html").read_bytes()
        project_offline = (static / "offline-project-clock.html").read_bytes()
        project_path = "/documents/projects/private-clock"
        project_state = {"offline": False, "loads": 0}
        clock_path = "/personnel?pwa=clock"
        clock_online = b'<form action="/personnel/punch/clock_in?pwa=clock" method="post"><button>Kommen</button></form>'
        requests = []
        clock_state = {"offline": False, "punches": 0}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                if self.path != "/personnel/punch/clock_in?pwa=clock":
                    self.send_error(404)
                    return
                clock_state["punches"] += 1
                body = b"synthetic punch accepted"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                preload = self.headers.get("Service-Worker-Navigation-Preload") is not None
                if self.path in ("/receipt", "/unreachable", "/unavailable", "/fast"):
                    requests.append((self.path, preload))
                if (self.path == "/unreachable" or (self.path == "/receipt" and preload)
                        or (self.path == clock_path and clock_state["offline"])
                        or (self.path == project_path and project_state["offline"])):
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.connection.close()
                    return
                if self.path == project_path:
                    project_state["loads"] += 1
                body = {
                    project_path: b"synthetic project clock online",
                    "/static/offline-project-clock.html": project_offline,
                    "/service-worker.js": worker,
                    "/static/offline.html": b"offline shell",
                    "/static/offline-clock.html": clock_offline,
                    clock_path: clock_online,
                    "/receipt": b"saved receipt",
                    "/unavailable": b"service unavailable",
                    "/fast": b"preloaded content",
                }.get(self.path, b"local fixture")
                self.send_response(503 if self.path == "/unavailable" else 200)
                self.send_header("Content-Type", "text/javascript" if self.path == "/service-worker.js" else "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, sync_playwright() as runtime:
            try:
                browser = runtime.chromium.launch(executable_path=os.environ.get("SIMPLEOFFICE_PWA_CHROMIUM") or None)
            except Error as exc:
                if "Executable doesn't exist" in str(exc):
                    self.skipTest("install Playwright Chromium")
                raise
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                page = browser.new_page(viewport={"width": 390, "height": 840})
                page.set_default_timeout(15000)
                page.goto(base)
                page.evaluate("() => navigator.serviceWorker.register('/service-worker.js')")
                page.wait_for_function("navigator.serviceWorker.controller !== null")
                for url, status, body in (
                    ("/receipt", 200, "saved receipt"),
                    ("/fast", 200, "preloaded content"),
                    ("/unavailable", 503, "service unavailable"),
                    ("/unreachable", 200, "offline shell"),
                ):
                    with self.subTest(url=url):
                        response = page.goto(base + url, wait_until="domcontentloaded")
                        self.assertEqual(status, response.status)
                        self.assertEqual(body, page.locator("body").inner_text())
                self.assertIn(("/receipt", True), requests)
                self.assertEqual(1, requests.count(("/receipt", False)))
                self.assertEqual(0, requests.count(("/fast", False)))
                self.assertEqual(0, requests.count(("/unavailable", False)))
                self.assertIn(("/unreachable", False), requests)
                clock_state["offline"] = True
                page.goto(base + clock_path, wait_until="domcontentloaded")
                self.assertIn("bestätigt keine Buchung", page.locator("body").inner_text())
                self.assertIn("does not confirm a clock entry", page.locator('p[lang="en"]').inner_text())
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                self.assertEqual(0, page.locator("form").count())
                self.assertEqual(0, clock_state["punches"])
                clock_state["offline"] = False
                retry = page.get_by_role("link", name="Erneut versuchen / Try again")
                self.assertGreaterEqual(retry.bounding_box()["height"], 44)
                page.keyboard.press("Tab")
                self.assertTrue(retry.evaluate("(link) => document.activeElement === link"))
                page.keyboard.press("Enter")
                self.assertEqual(0, clock_state["punches"])
                page.get_by_role("button", name="Kommen").click()
                self.assertIn("synthetic punch accepted", page.locator("body").inner_text())
                self.assertEqual(1, clock_state["punches"])
                posted = []
                page.on("request", lambda request: posted.append(request.url) if request.method == "POST" else None)
                project_state["offline"] = True
                page.goto(base + project_path, wait_until="domcontentloaded")
                self.assertIn("Projektzeit offline", page.locator("h1").inner_text())
                self.assertIn("lässt sich nicht prüfen", page.locator("main p").first.inner_text())
                self.assertEqual(0, page.locator("form").count())
                self.assertEqual(0, project_state["loads"])
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                project_state["offline"] = False
                page.keyboard.press("Tab")
                retry = page.get_by_role("link", name="Erneut versuchen / Try again")
                self.assertTrue(retry.evaluate("(link) => document.activeElement === link"))
                page.keyboard.press("Enter")
                self.assertEqual("synthetic project clock online", page.locator("body").inner_text())
                self.assertEqual(1, project_state["loads"])
                self.assertEqual([], posted)
            finally:
                browser.close()
                server.shutdown()
                thread.join(timeout=5)

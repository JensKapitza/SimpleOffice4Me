"""A local browser fixture that drains its HTTP handlers before teardown."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
import unittest
from unittest.mock import patch
from urllib.request import ProxyHandler, build_opener

from tests import test_inventory_work_hub_browser as fixture


class BrowserHttpLifecycleTest(unittest.TestCase):
    def test_opt_in_origin_waits_for_an_accepted_request_at_teardown(self):
        entered = Event()
        finish = Event()
        shutdown = Event()
        closing = Event()
        origins = Queue()

        def app(environ, start_response):
            entered.set()
            if not finish.wait(5):
                raise TimeoutError("test request did not receive its completion signal")
            start_response("200 OK", [("Content-Type", "text/plain")])
            return [b"finished"]

        make_server = fixture.make_server

        def observe_server_close(*args, **kwargs):
            server = make_server(*args, **kwargs)
            close = server.server_close

            def observed_close():
                closing.set()
                close()

            server.server_close = observed_close
            return server

        def run_origin():
            with fixture.app_origin(drain_requests=True) as origin:
                origins.put(origin)
                if not shutdown.wait(5):
                    raise TimeoutError("test origin did not receive its shutdown signal")

        def fetch(origin):
            with build_opener(ProxyHandler({})).open(origin, timeout=5) as response:
                return response.read()

        with patch.object(fixture, "app", app), patch.object(
            fixture, "make_server", side_effect=observe_server_close,
        ), ThreadPoolExecutor(max_workers=2) as pool:
            worker = pool.submit(run_origin)
            try:
                request = pool.submit(fetch, origins.get(timeout=3))
                self.assertTrue(entered.wait(3))
                shutdown.set()
                self.assertTrue(closing.wait(3))
                self.assertFalse(worker.done(), "fixture exited while an HTTP request was still active")
                with self.assertRaises(TimeoutError):
                    worker.result(timeout=.1)
            finally:
                shutdown.set()
                finish.set()
            self.assertEqual(b"finished", request.result(timeout=3))
            self.assertIsNone(worker.result(timeout=3))

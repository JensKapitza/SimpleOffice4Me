"""Synthetic loopback response framing; no external model or credentials."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.contextflow.provider_transport import request_json
from app.contextflow.vision import VisionError


class ProviderResponseFramingTests(unittest.TestCase):
    def setUp(self):
        self.body = json.dumps({"model": "synthetic", "done": True}).encode()
        self.extra_length = 0
        self.length_headers = None
        self.chunked = False
        self.requests = []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                fixture.requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                if fixture.length_headers is not None:
                    for value in fixture.length_headers:
                        self.send_header("Content-Length", value)
                elif fixture.extra_length is not None:
                    self.send_header("Content-Length", str(len(fixture.body) + fixture.extra_length))
                if fixture.chunked:
                    self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if fixture.chunked:
                    self.wfile.write(f"{len(fixture.body):x}\r\n".encode() + fixture.body + b"\r\n0\r\n\r\n")
                else:
                    self.wfile.write(fixture.body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def test_truncated_valid_json_is_rejected_without_retry(self):
        self.extra_length = 10
        for path in ("/api/chat", "/chat/completions"):
            with self.subTest(path=path), self.assertRaises(VisionError):
                request_json(self.endpoint, "", path, {}, timeout=3)
        self.assertEqual(["/api/chat", "/chat/completions"], self.requests)

    def test_complete_fixed_and_close_delimited_json_remain_valid(self):
        for extra in (0, None):
            self.extra_length = extra
            for path in ("/api/chat", "/chat/completions"):
                with self.subTest(extra=extra, path=path):
                    self.assertEqual(json.loads(self.body), request_json(self.endpoint, "", path, {}, timeout=3))
        self.assertEqual(["/api/chat", "/chat/completions"] * 2, self.requests)

    def test_invalid_or_duplicate_length_is_rejected_without_retry(self):
        exact = str(len(self.body))
        for lengths in (["invalid"], ["-1"], ["+" + exact], [exact, str(len(self.body) + 10)]):
            self.length_headers = lengths
            for path in ("/api/chat", "/chat/completions"):
                with self.subTest(lengths=lengths, path=path), self.assertRaises(VisionError):
                    request_json(self.endpoint, "", path, {}, timeout=3)
        self.assertEqual(["/api/chat", "/chat/completions"] * 4, self.requests)

    def test_explicit_length_is_independent_of_http_parser(self):
        exact = str(len(self.body))
        for lengths in (["9" * 5000], [exact, exact]):
            self.length_headers = lengths
            for path in ("/api/chat", "/chat/completions"):
                with self.subTest(lengths=len(lengths), path=path), self.assertRaises(VisionError):
                    request_json(self.endpoint, "", path, {}, timeout=3)
        self.length_headers = ["0" * 32 + exact]
        for path in ("/api/chat", "/chat/completions"):
            with self.subTest(path=path):
                self.assertEqual(json.loads(self.body), request_json(self.endpoint, "", path, {}, timeout=3))
        self.assertEqual(["/api/chat", "/chat/completions"] * 3, self.requests)

    def test_chunked_response_requires_unambiguous_framing(self):
        self.chunked = True
        self.extra_length = None
        for path in ("/api/chat", "/chat/completions"):
            self.length_headers = [str(len(self.body))]
            with self.subTest(path=path), self.assertRaises(VisionError):
                request_json(self.endpoint, "", path, {}, timeout=3)
            self.length_headers = None
            self.assertEqual(json.loads(self.body), request_json(self.endpoint, "", path, {}, timeout=3))
        self.assertEqual(["/api/chat"] * 2 + ["/chat/completions"] * 2, self.requests)

    def test_ambiguous_json_members_and_nonstandard_constants_are_rejected(self):
        cases = (
            b'{"model":"other","model":"synthetic"}',
            b'{"message":{"content":"first","content":"second"}}',
            b'{"message":{"role":"assistant","r\\u006fle":"user"}}',
            b'{"usage":{"value":NaN}}',
            b'{"usage":{"value":Infinity}}',
            b'{"usage":{"value":-Infinity}}',
        )
        for body in cases:
            self.body = body
            for path in ("/api/chat", "/chat/completions"):
                with self.subTest(body=body, path=path), self.assertRaises(VisionError):
                    request_json(self.endpoint, "", path, {}, timeout=3)
        self.assertEqual(["/api/chat", "/chat/completions"] * len(cases), self.requests)

    def test_distinct_nested_objects_and_standard_numbers_remain_valid(self):
        self.body = (b'{"model":"synthetic","choices":[{"message":{"content":"first"}},'
                     b'{"message":{"content":"second"}}],"usage":{"rate":1.25,"total":5}}')
        for path in ("/api/chat", "/chat/completions"):
            with self.subTest(path=path):
                self.assertEqual(json.loads(self.body), request_json(self.endpoint, "", path, {}, timeout=3))
        self.assertEqual(["/api/chat", "/chat/completions"], self.requests)

    def test_json_float_overflow_is_rejected_without_retry(self):
        for number in (b"1e309", b"-1e309", b"9.9e999"):
            self.body = b'{"usage":{"value":' + number + b'}}'
            for path in ("/api/chat", "/chat/completions"):
                with self.subTest(number=number, path=path), self.assertRaises(VisionError):
                    request_json(self.endpoint, "", path, {}, timeout=3)
        self.assertEqual(["/api/chat", "/chat/completions"] * 3, self.requests)

    def test_finite_exponents_remain_valid(self):
        self.body = b'{"usage":{"large":1e308,"small":-1e-300,"zero":0e999}}'
        for path in ("/api/chat", "/chat/completions"):
            with self.subTest(path=path):
                self.assertEqual(json.loads(self.body), request_json(self.endpoint, "", path, {}, timeout=3))
        self.assertEqual(["/api/chat", "/chat/completions"], self.requests)

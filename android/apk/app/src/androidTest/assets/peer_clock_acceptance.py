"""Disposable test fixture for bidirectional peer clocks with the Android HTTP pool."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
import os
import socket
import ssl
import sys
import tempfile
import threading
from unittest.mock import patch
from wsgiref.simple_server import make_server

from flask import Flask, current_app

from app import federation_remote_clock_client as client
from app.federation_remote_clock import bp
from app.federation_store import FederationStore
from app.federation_trust_store import FederationTrustStore
from app.lan_proxy import LanProxyHeadersMiddleware, LanProxyRuntime
from app.lan_proxy_self_signed import ensure_self_signed_certificate
from android_runtime import PooledServer, QuietRequestHandler


@contextmanager
def _instance(base, name, cert, key):
    app = Flask(name)
    root = base / name
    root.mkdir()
    app.config.update(SECRET_KEY=f"fixture-{name}-only", DOCUMENT_ROOT=str(root))
    app.register_blueprint(bp)
    app.wsgi_app = LanProxyHeadersMiddleware(app, app.wsgi_app)
    with make_server(
        "127.0.0.1", 0, app, server_class=PooledServer, handler_class=QuietRequestHandler,
    ) as backend:
        thread = threading.Thread(target=backend.serve_forever, daemon=True)
        thread.start()
        proxy = LanProxyRuntime()
        try:
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            status = proxy.start(
                app, {"enabled": True, "bind_host": "127.0.0.1", "port": port,
                      "tls_cert": cert, "tls_key": key},
                backend_host="127.0.0.1", backend_port=backend.server_port, document_root=root,
            )
            if status["state"] != "running":
                raise RuntimeError("proxy_not_ready")
            yield app, root, f"https://127.0.0.1:{port}"
        finally:
            proxy.stop()
            backend.shutdown()
            thread.join(timeout=3)


def _grant(local, peer, *, send=True, receive=True):
    app, root, _ = local
    with app.app_context():
        FederationStore(root).save_peer(
            peer[0].name, peer[0].name, peer[2], "synthetic-clock-acceptance-token",
            policy={"remote_clock": {"send": send, "receive": receive}},
        )
        FederationTrustStore(root).set_trust(
            peer[0].name, trust_level="NORMAL", verification="VERIFIED_ADMIN",
        )


def _fetch(local, peer):
    with local[0].app_context():
        value = client.fetch_peer_clock(local[1], peer[0].name)
    if value["kind"] != "clock":
        raise AssertionError("reply_kind")
    return value


def _must_raise(kind, callable_, *args):
    try:
        callable_(*args)
    except kind:
        return
    raise AssertionError(f"expected_{kind.__name__}")


def _trust_fixture_certificate(cert_path):
    """Extend the test-only default trust store, including on Chaquopy."""
    original = ssl.SSLContext.set_default_verify_paths

    def load_paths(context):
        original(context)
        context.load_verify_locations(cafile=str(cert_path))

    return patch.object(ssl.SSLContext, "set_default_verify_paths", load_paths)


def verify_clock_proxy(temp_parent, *, require_android=True):
    if require_android and sys.platform != "android":
        raise AssertionError("not_android")
    return _verify_clock_steps(temp_parent)


def _verify_clock_steps(temp_parent):
    with ExitStack() as stack:
        with _step("temp"):
            tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="peer-clock-test-", dir=temp_parent))
            base = Path(tmp)
            stack.enter_context(patch.dict(os.environ, {"SIMPLEOFFICE_LAN_PROXY_TLS_DIR": str(base)}))
        with _step("identity"):
            cert, key = ensure_self_signed_certificate("127.0.0.1")
        with _step("listeners"):
            a = stack.enter_context(_instance(base, "clock-fixture-a", cert, key))
            b = stack.enter_context(_instance(base, "clock-fixture-b", cert, key))
        with _step("grants"):
            _grant(a, b)
            _grant(b, a)
            stack.enter_context(patch.object(client, "local_peer_id", side_effect=lambda: current_app.name))
        with _step("untrusted"):
            _must_raise(ConnectionError, _fetch, a, b)
        with _step("parallel"):
            stack.enter_context(_trust_fixture_certificate(base / cert))
            with ThreadPoolExecutor(2) as pool:
                outgoing = (pool.submit(_fetch, a, b), pool.submit(_fetch, b, a))
                for future in outgoing:
                    future.result(timeout=12)
        with _step("provider_revoke"):
            _grant(b, a, send=False)
            _must_raise(PermissionError, _fetch, a, b)
            _fetch(b, a)
        with _step("consumer_revoke"):
            _grant(a, b, receive=False)
            with patch.object(client, "resolve_pinned_endpoint", side_effect=AssertionError("network_on_denial")):
                _must_raise(PermissionError, _fetch, a, b)
    return "pass"


def android_clock_acceptance(temp_parent):
    """Report only fixed test stages and exception types, never payloads."""
    stage = "runtime"
    try:
        if sys.platform != "android":
            raise AssertionError("not_android")
        return _verify_clock_steps(temp_parent)
    except _StepFailure as exc:
        return exc.code
    except Exception as exc:
        return f"{stage}/{type(exc).__name__}"


class _StepFailure(Exception):
    def __init__(self, stage, cause):
        self.code = f"{stage}/{type(cause).__name__}"
        super().__init__(self.code)


@contextmanager
def _step(stage):
    try:
        yield
    except Exception as exc:
        raise _StepFailure(stage, exc) from exc

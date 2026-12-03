"""Loopback-only console and optional local floor receiver."""

from _thread import interrupt_main
from contextlib import contextmanager
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from threading import Event, Thread

from simpleoffice_runtime_support import require_supported_runtime

HOST = "127.0.0.1"
DEFAULT_PORT = 8080
_RECEIVER_READY = b"Station bereit.\n"
_HOME = """<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Klingelstation | SimpleOffice4Me</title></head>
<body><main><h1>Klingelstation</h1>
<p>SimpleOffice4Me läuft im Profil Klingelstation. Office-Module sind hier nicht geladen.</p>
<p>{receiver_status}</p>
<p><a href="/">Status neu laden</a></p>
<p>Vorschau: Diese Seite steuert noch keine Klingel, Kamera oder Kopplung.</p>
</main></body></html>"""


def station_port(port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Für die Klingelstation einen lokalen Port zwischen 1024 und 65535 wählen.")
    return port


def create_app(port, receiver_ready=None):
    """Assemble only the neutral start view; never import the full Office app."""
    port = station_port(port)
    from flask import Flask, Response, abort, request

    app = Flask("simpleoffice_intercom_profile", static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 1024
    expected_hosts = {f"{HOST}:{port}", f"localhost:{port}"}

    @app.before_request
    def require_local_display():
        if request.host not in expected_hosts:
            abort(400)

    @app.after_request
    def limit_browser_access(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.get("/")
    def station_home():
        status = "Vorschau ohne Rufempfänger."
        if receiver_ready is not None:
            status = ("Rufempfänger bereit. Kamera und Ton sind damit nicht geprüft."
                      if receiver_ready() else "Rufempfänger wird gestartet oder wartet auf die lokale Adresse.")
        return Response(_HOME.format(receiver_status=status), mimetype="text/html")

    return app


def receiver_command(config):
    if sys.platform != "linux" or os.getuid() == 0:
        raise ValueError("Für den Klingelempfänger ein unprivilegiertes Linux-Konto verwenden.")
    here = Path(__file__).resolve().parent
    runner = here / "_intercom_runtime" / "run_station.py"
    if not runner.is_file():
        runner = here.parent / "examples" / "intercom" / "run_station.py"
    if not runner.is_file():
        raise ValueError("Der Klingelempfänger fehlt in dieser Installation.")
    return [sys.executable, "-E", str(runner), "--config", str(Path(config).absolute())]


@contextmanager
def local_receiver(command, *, capture_status=False):
    if command is None:
        yield
        return
    checked = subprocess.run([*command, "--check-config"], stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=10)
    if checked.returncode:
        raise ValueError("Lokale Stationskonfiguration ungültig.")
    worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True,
                              stdout=subprocess.PIPE if capture_status else None)
    try:
        yield worker
    finally:
        if worker.poll() is None:
            worker.terminate()
            try:
                worker.wait(timeout=8)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
        if worker.stdout is not None:
            worker.stdout.close()


def watch_readiness(stream, ready, buffered):
    """Use only the bounded readiness line from the owned local child."""
    if stream is None or not select.select([stream], [], [], 0)[0]:
        return stream
    chunk = os.read(stream.fileno(), len(_RECEIVER_READY) + 1)
    if not chunk:
        return None
    if ready.is_set() or buffered == b"!":
        return stream
    buffered.extend(chunk)
    if buffered == _RECEIVER_READY:
        ready.set()
        print("Station bereit.", flush=True)
    elif not _RECEIVER_READY.startswith(buffered):
        print("Rufbereitschaft konnte nicht bestätigt werden. Journal prüfen.", file=sys.stderr, flush=True)
        buffered[:] = b"!"
    return stream


def run_with_receiver(server, worker, ready=None):
    """Stop the HTTP loop if the explicitly configured receiver exits."""
    if worker is None:
        server.run()
        return
    done = Event()
    failed = Event()

    def watch():
        stream = worker.stdout if ready is not None else None
        buffered = bytearray()
        while not done.wait(0.25):
            if worker.poll() is not None:
                failed.set()
                interrupt_main()
                return
            if stream is not None:
                try:
                    stream = watch_readiness(stream, ready, buffered)
                except (OSError, ValueError):
                    # A status-pipe failure must not stop receiver supervision.
                    ready.clear()
                    stream = None
                    print("Rufbereitschaft konnte nicht gelesen werden. Journal prüfen.", file=sys.stderr, flush=True)

    watcher = Thread(target=watch, name="intercom-receiver-watch", daemon=True)
    watcher.start()
    try:
        try:
            server.run()
        finally:
            done.set()
            watcher.join()
    except KeyboardInterrupt:
        pass  # Failure is accounted separately from a requested stop below.
    if failed.is_set() or worker.poll() is not None:
        print("Klingelempfänger wurde beendet; Klingelprofil gestoppt. Empfangsport und Journal prüfen.",
              file=sys.stderr, flush=True)
        raise SystemExit(1)


def _stop_profile(_signum, _frame):
    raise KeyboardInterrupt


def serve_station_profile(port, config=None):
    require_supported_runtime()
    port = station_port(port)
    from waitress import create_server

    command = None if config is None else receiver_command(config)
    ready = Event()
    worker = None
    receiver_ready = None if command is None else lambda: ready.is_set() and worker is not None and worker.poll() is None
    server = create_server(create_app(port, receiver_ready), host=HOST, port=port, threads=2, connection_limit=16,
                           max_request_header_size=8192, max_request_body_size=1024,
                           clear_untrusted_proxy_headers=True)
    previous = signal.signal(signal.SIGTERM, _stop_profile)
    try:
        with local_receiver(command, capture_status=True) as worker:
            print(f"SimpleOffice4Me: Klingelstation unter http://{HOST}:{port} (lokale Vorschau).", flush=True)
            run_with_receiver(server, worker, ready)
    except KeyboardInterrupt:
        return
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Prüfung der Stationskonfiguration dauerte zu lange.") from exc
    finally:
        signal.signal(signal.SIGTERM, previous)
        server.close()
        server.task_dispatcher.shutdown()

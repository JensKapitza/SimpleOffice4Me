#!/usr/bin/env python3
"""First-start wizard and production WSGI server launcher.

The platform scripts create the virtual environment and install dependencies.
This module deliberately uses only the Python standard library until the
configured application is started.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import runpy
import signal
import socket
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
CONFIG_PATH = PROJECT_ROOT / "instance" / "simpleoffice.json"
SCAN_STATUS_FILE_INTERVAL = 250
SCAN_STATUS_TIME_INTERVAL = 2.0
_SAFE_CITY = re.compile(r"[\w .,'()/-]{1,120}\Z", re.UNICODE)
_SAFE_REGION = re.compile(r"[a-z0-9_-]{1,80}\Z")


def master_identity_status() -> dict[str, object]:
    """Return the immutable master identity compiled into this package."""
    values = runpy.run_path(str(PROJECT_ROOT / "app" / "build_master.py"))
    url = str(values.get("LICENSE_MASTER_URL") or "").strip()
    peer_id = str(values.get("LICENSE_MASTER_PEER_ID") or "").strip()
    return {
        "configured": bool(url and peer_id),
        "url": url,
        "peer_id": peer_id,
        "is_master": bool(values.get("LICENSE_MASTER_MODE")),
    }


def print_master_identity_status() -> None:
    identity = master_identity_status()
    configured = bool(identity["configured"])
    is_master = bool(identity["is_master"])
    role = "Server/Lizenz-Master" if is_master else "Client"
    url_label = "Oeffentliche Server-URL" if is_master else "Lizenz-Master-URL"
    print("Master-Identitaet:")
    print(f"  Status: {'gesetzt' if configured else 'NICHT GESETZT'}")
    print(f"  Rolle: {role}")
    print(f"  {url_label}: {identity['url'] or '(leer)'}")
    print(f"  Peer-ID: {identity['peer_id'] or '(leer)'}")
    print("  Quelle: im installierten Paket festgeschrieben (app/build_master.py)")
    print("  Pruefen: simpleoffice4me master-status")
    print("  Aenderung: Paket mit neuer URL/Peer-ID neu bauen und installieren; keine Laufzeit-Umschaltung.")


def _integer_setting(name: str, default: int, minimum: int, maximum: int) -> int:
    raw = os.environ.get(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} muss eine ganze Zahl sein.") from exc
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} muss zwischen {minimum} und {maximum} liegen.")
    return value


def _server_section(document_root: str | None = None) -> dict[str, object]:
    """Persisted server section for this document root (stdlib-only read)."""
    if not document_root:
        return {}
    try:
        from simpleoffice_server_config import stored_server_settings
    except ImportError:
        return {}
    section = stored_server_settings(document_root)
    return section if isinstance(section, dict) else {}


def waitress_options(
    config: dict[str, object],
    max_request_body_size: int,
    document_root: str | None = None,
) -> dict[str, object]:
    """Effective WSGI bind: explicit environment wins over the persisted
    `server` section, which wins over the first-start config file. Invalid
    values stop the start instead of starting with surprises."""
    from simpleoffice_server_config import strict_server_settings

    stored = {"host": str(config["host"]), "port": int(config["port"])}
    stored.update(_server_section(document_root))
    try:
        server = strict_server_settings(stored=stored)
    except ValueError as exc:
        raise RuntimeError(f"Servereinstellung ungültig: {exc}") from exc
    options: dict[str, object] = {
        "host": server["host"],
        "port": server["port"],
        "threads": server["wsgi_threads"],
        "channel_timeout": server["wsgi_channel_timeout"],
        "max_request_body_size": max_request_body_size,
        "expose_tracebacks": False,
        "ident": "SimpleOffice4Me",
    }
    if int(server["trusted_proxy_hops"]) > 0:
        options["clear_untrusted_proxy_headers"] = False
    return options


def running_web_pid() -> int | None:
    from tools import service_control

    record = service_control.read("web")
    if not record:
        return None
    if service_control.process_matches(record):
        return int(record["pid"])
    service_control.unregister("web", int(record["pid"]))
    return None


def endpoint_available(host: str, port: int) -> bool:
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise RuntimeError(f"Bind-Adresse kann nicht aufgelöst werden: {host}") from exc

    checked = False
    seen: set[tuple[object, ...]] = set()
    for family, socktype, proto, _canonname, sockaddr in addresses:
        key = (family, socktype, proto, sockaddr)
        if key in seen:
            continue
        seen.add(key)
        try:
            with socket.socket(family, socktype, proto) as probe:
                if os.name != "nt":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(sockaddr)
            checked = True
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                return False
            raise
    return checked


def should_report_scan_progress(current_files: int, last_files: int, now: float, last_at: float) -> bool:
    return current_files - last_files >= SCAN_STATUS_FILE_INTERVAL or now - last_at >= SCAN_STATUS_TIME_INTERVAL


def _effective_server(document_root: str | None = None) -> dict[str, object]:
    """Lenient effective settings for worker toggles (never crash here)."""
    from simpleoffice_server_config import effective_server_settings

    return effective_server_settings(
        document_root if document_root else None,
        stored=_server_section(document_root),
    )


def background_index_enabled(document_root: str | None = None) -> bool:
    return bool(_effective_server(document_root)["background_index_enabled"])


def start_index_worker(document_root: str) -> subprocess.Popen[bytes] | None:
    if not background_index_enabled(document_root):
        return None
    command = [sys.executable, "-m", "tools.index_worker", "--root", document_root]
    options: dict[str, object] = {"cwd": str(PROJECT_ROOT), "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        options["creationflags"] = 0x00004000
    else:
        options["start_new_session"] = True
    return subprocess.Popen(command, **options)


def start_osm_index_worker(document_root: str, *, force: bool = False, city: str = "") -> subprocess.Popen[bytes]:
    if city and not _SAFE_CITY.fullmatch(city):
        raise ValueError("Ungültiger Ortsname für OSM-Indexworker")
    command = [sys.executable, "-m", "tools.osm_index_worker"]
    environment = os.environ.copy()
    environment["SIMPLEOFFICE_WORKER_ROOT"] = document_root
    environment["SIMPLEOFFICE_OSM_FORCE"] = "1" if force else "0"
    environment["SIMPLEOFFICE_OSM_CITY"] = city
    options: dict[str, object] = {"cwd": str(PROJECT_ROOT), "stdin": subprocess.DEVNULL, "env": environment}
    if os.name == "nt":
        options["creationflags"] = 0x00004000
    else:
        options["start_new_session"] = True
    return subprocess.Popen(command, **options)


def osm_index_enabled(document_root: str | None = None) -> bool:
    return bool(_effective_server(document_root)["osm_index_enabled"])


def start_osm_download_worker(document_root: str, region: str) -> subprocess.Popen[bytes]:
    if not _SAFE_REGION.fullmatch(region):
        raise ValueError("Ungültige OSM-Region")
    command = [sys.executable, "-m", "tools.osm_download_worker"]
    environment = os.environ.copy()
    environment["SIMPLEOFFICE_WORKER_ROOT"] = document_root
    environment["SIMPLEOFFICE_OSM_REGION"] = region
    options: dict[str, object] = {"cwd": str(PROJECT_ROOT), "stdin": subprocess.DEVNULL, "env": environment}
    if os.name == "nt":
        options["creationflags"] = 0x00004000
    else:
        options["start_new_session"] = True
    return subprocess.Popen(command, **options)


def datalogger_enabled(document_root: str | None = None) -> bool:
    return bool(_effective_server(document_root)["datalogger_enabled"])


def start_datalogger_worker(document_root: str) -> subprocess.Popen[bytes] | None:
    if not datalogger_enabled(document_root):
        return None
    options: dict[str, object] = {"cwd": str(PROJECT_ROOT), "stdin": subprocess.DEVNULL}
    if os.name == "nt":
        options["creationflags"] = 0x00004000
    else:
        options["start_new_session"] = True
    return subprocess.Popen([sys.executable, "-m", "tools.datalogger_worker", "--root", document_root], **options)


def stop_worker(worker: subprocess.Popen[bytes] | None) -> None:
    if worker is None or worker.poll() is not None:
        return
    worker.terminate()
    try:
        worker.wait(timeout=10)
    except subprocess.TimeoutExpired:
        print(f"Hintergrunddienst PID {worker.pid} reagiert nicht auf SIGTERM; kein erzwungenes Beenden.", file=sys.stderr)


def start_mini_worker(document_root: str | None = None) -> subprocess.Popen[bytes] | None:
    from simpleoffice_mini_core import default_config_path, read_status
    server = _effective_server(document_root)
    if not server["mini_services_autostart"]:
        return None
    # Containers and systemd already have a separately privileged worker role.
    if server["container_role"] in {"web", "error-relay"}:
        return None
    path = default_config_path().resolve()
    if read_status(path).get("state") in {"running", "degraded", "starting"}:
        return None
    return subprocess.Popen([sys.executable, "-m", "tools.mini_services", "--config", str(path)],
                            cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL)


def default_document_root() -> Path:
    documents = Path.home() / "Documents"
    return documents / "SimpleOffice4Me"


def load_config() -> dict[str, object] | None:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def save_config(config: dict[str, object]) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = CONFIG_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(CONFIG_PATH)


def first_start_configure(interactive: bool = True) -> dict[str, object]:
    existing = load_config()
    if existing is not None:
        return existing

    default_root = default_document_root()
    document_root = default_root
    port = 8080
    if interactive and sys.stdin.isatty():
        print("SimpleOffice4Me – Ersteinrichtung")
        answer = input(f"Dokumentordner [{default_root}]: ").strip()
        if answer:
            document_root = Path(answer).expanduser()
        answer = input("Lokaler Port [8080]: ").strip()
        if answer:
            try:
                port = int(answer)
            except ValueError:
                print("Ungültiger Port, 8080 wird verwendet.")

    config: dict[str, object] = {"version": 1, "document_root": str(document_root.resolve()), "host": "127.0.0.1", "port": port}
    save_config(config)
    return config


def start(configure_only: bool = False) -> None:
    from tools.local_env import load_parent_env_file
    load_parent_env_file()
    from simpleoffice_runtime_support import require_supported_runtime
    try:
        require_supported_runtime()
    except RuntimeError as exc:
        print(f"SimpleOffice4Me wurde nicht gestartet: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(78) from exc
    config = first_start_configure()
    if configure_only:
        print(f"Einrichtung gespeichert: {CONFIG_PATH}")
        print_master_identity_status()
        return

    print_master_identity_status()

    existing_pid = running_web_pid()
    if existing_pid is not None:
        print(f"SimpleOffice4Me läuft bereits (PID {existing_pid}). Kein zweiter Server oder Indexdienst wird gestartet.", flush=True)
        return

    document_root = str(config["document_root"])
    os.environ["SIMPLEOFFICE_DOCUMENT_ROOT"] = document_root

    from tools.service_control import register, unregister
    from app import app
    from app.audio_streamer import manager as audio_manager
    from app.audio_output_worker import worker as announcement_worker
    from app.library.book_scan_shares import start_share_maintenance
    options = waitress_options(config, int(app.config["MAX_CONTENT_LENGTH"]), document_root)
    host = str(options["host"])
    port = int(options["port"])
    try:
        available = endpoint_available(host, port)
    except (OSError, RuntimeError) as exc:
        print(f"SimpleOffice4Me konnte den HTTP-Endpunkt {host}:{port} nicht prüfen: {exc}", file=sys.stderr, flush=True)
        return
    if not available:
        print(f"SimpleOffice4Me wurde nicht gestartet: http://{host}:{port} ist bereits belegt. Kein zweiter Server oder Hintergrunddienst wurde gestartet.", file=sys.stderr, flush=True)
        return

    register("web", os.getpid(), "tools.launcher")
    try:
        from app.sftp_service import autostart as sftp_autostart
        sftp_autostart(document_root)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"SFTP-Autostart fehlgeschlagen ({type(exc).__name__}). Mini-Service-Konfiguration prüfen.", file=sys.stderr)
    try:
        from app.litellm_service import autostart as litellm_autostart
        with app.app_context():
            litellm_autostart()
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"LiteLLM-Autostart fehlgeschlagen ({type(exc).__name__}). Mini-Service-Konfiguration prüfen.", file=sys.stderr)
    try:
        mini_worker = start_mini_worker(document_root)
    except (OSError, ValueError) as exc:
        mini_worker = None
        print(f"Mini-Services Worker konnte nicht gestartet werden ({type(exc).__name__}). Dienststatus und Rechte prüfen.", file=sys.stderr)
    try:
        worker = start_index_worker(document_root)
    except OSError as exc:
        worker = None
        from app.document_store import DocumentStore
        DocumentStore(document_root).set_scan_status({"state": "failed", "error": f"Indexdienst konnte nicht gestartet werden: {exc}"})
        print(f"Indexdienst konnte nicht gestartet werden: {exc}", file=sys.stderr, flush=True)
    if osm_index_enabled(document_root):
        try:
            osm_worker = start_osm_index_worker(document_root, force=os.environ.get("SIMPLEOFFICE_OSM_REINDEX_ON_START", "").strip().casefold() in {"1", "true", "yes", "on"})
        except OSError as exc:
            osm_worker = None
            print(f"OSM-Indexdienst konnte nicht gestartet werden: {exc}", file=sys.stderr, flush=True)
    else:
        osm_worker = None
    try:
        datalogger_worker = start_datalogger_worker(document_root)
    except OSError as exc:
        datalogger_worker = None
        print(f"Datenloggerdienst konnte nicht gestartet werden: {exc}", file=sys.stderr, flush=True)
    index_message = f"Indexdienst PID {worker.pid} startet getrennt." if worker is not None else "Automatischer Indexdienst ist deaktiviert oder nicht verfügbar."
    print(f"SimpleOffice4Me läuft mit Waitress unter http://{host}:{port} ({options['threads']} Threads); {index_message}", flush=True)
    from waitress import serve

    previous_handlers: dict[int, object] = {}
    def request_stop(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_stop)
    share_maintenance_stop = start_share_maintenance(document_root)
    try:
        audio_manager.start_background()
        announcement_worker.start_background()
        app.config["LAN_PROXY_BACKEND_HOST"] = "127.0.0.1"
        app.config["LAN_PROXY_BACKEND_PORT"] = port
        from app.lan_proxy import configure_lan_proxy, lan_proxy_runtime
        proxy_status = configure_lan_proxy(app, document_root, "127.0.0.1", port)
        if proxy_status["state"] == "error":
            print(f"LAN-Proxy konnte nicht starten: {proxy_status['message']}.", file=sys.stderr, flush=True)
        from app.google_calendar_worker import google_calendar_background
        from app.upload_staging_runtime import upload_staging_runtime
        try:
            with upload_staging_runtime(app), google_calendar_background(app):
                serve(app, **options)
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            print(f"SimpleOffice4Me wurde nicht gestartet: http://{host}:{port} wurde zwischen Vorprüfung und Serverstart belegt.", file=sys.stderr, flush=True)
    finally:
        share_maintenance_stop.set()
        audio_manager.stop_all()
        announcement_worker.stop()
        from app.lan_proxy import lan_proxy_runtime
        lan_proxy_runtime.stop(state="stopped", message="Web process stopped")
        stop_worker(worker)
        stop_worker(osm_worker)
        stop_worker(datalogger_worker)
        stop_worker(mini_worker)
        if worker is not None and worker.poll() is not None:
            unregister("index", worker.pid)
        unregister("web", os.getpid())
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


def main() -> None:
    if sys.argv[1:2] == ["mini-services"]:
        from tools.mini_services import main as mini_main
        mini_main(sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description="SimpleOffice4Me launcher")
    parser.add_argument(
        "command",
        nargs="?",
        choices=("start", "setup", "status", "master-status", "stop", "restart"),
        default="start",
    )
    parser.add_argument("--server-profile", choices=("office", "intercom"), default="office")
    parser.add_argument("--station-port", type=int)
    parser.add_argument("--station-config", metavar="DATEI")
    parser.add_argument("--station-display-key", metavar="DATEI")
    args = parser.parse_args()
    if args.server_profile == "intercom":
        if args.command != "start":
            parser.error("Das Profil Klingelstation unterstützt hier nur start.")
        from tools.intercom_profile import DEFAULT_PORT, serve_station_profile
        port = DEFAULT_PORT if args.station_port is None else args.station_port
        try:
            display = {} if args.station_display_key is None else {"display_key": args.station_display_key}
            serve_station_profile(port, args.station_config, **display)
        except (OSError, RuntimeError, ValueError):
            print("Klingelprofil konnte nicht starten. Port und lokale Stationskonfiguration prüfen.", file=sys.stderr)
            raise SystemExit(78) from None
        return
    if any(value is not None for value in (args.station_port, args.station_config, args.station_display_key)):
        parser.error("--station-port, --station-config und --station-display-key gelten nur für das Profil Klingelstation.")
    if args.command in {"start", "restart", "setup"}:
        from simpleoffice_runtime_support import require_supported_runtime
        try:
            require_supported_runtime()
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(78) from exc
    if args.command == "master-status":
        print_master_identity_status()
        return
    from tools import service_control
    if args.command == "status":
        print("Laufende Dienste: " + (", ".join(service_control.running_roles()) or "keine"))
        print_master_identity_status()
        return
    if args.command in {"stop", "restart"}:
        if not service_control.stop():
            raise SystemExit(1)
        if args.command == "stop":
            return
    start(configure_only=args.command == "setup")


if __name__ == "__main__":
    main()

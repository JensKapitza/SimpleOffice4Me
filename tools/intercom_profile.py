"""Loopback-only startup preview of the SimpleOffice4Me station profile."""

from simpleoffice_runtime_support import require_supported_runtime

HOST = "127.0.0.1"
DEFAULT_PORT = 8080
_HOME = """<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Klingelstation | SimpleOffice4Me</title></head>
<body><main><h1>Klingelstation</h1>
<p>SimpleOffice4Me läuft im Profil Klingelstation. Office-Module sind hier nicht geladen.</p>
<p>Vorschau: Diese Seite steuert noch keine Klingel, Kamera oder Kopplung.</p>
</main></body></html>"""


def station_port(port):
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("Für die Klingelstation einen lokalen Port zwischen 1024 und 65535 wählen.")
    return port


def create_app(port):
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
        return Response(_HOME, mimetype="text/html")

    return app


def serve_station_profile(port):
    require_supported_runtime()
    port = station_port(port)
    from waitress import serve

    app = create_app(port)
    print(f"SimpleOffice4Me: Klingelstation unter http://{HOST}:{port} (lokale Vorschau).", flush=True)
    serve(app, host=HOST, port=port, threads=2, connection_limit=16,
          max_request_header_size=8192, max_request_body_size=1024, clear_untrusted_proxy_headers=True)

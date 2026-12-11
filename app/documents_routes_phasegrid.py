"""Authenticated, opt-in PhaseGrid document archive and offline decoder."""
from __future__ import annotations

import base64
import hashlib
import io
from pathlib import Path
from time import perf_counter
import shutil
import subprocess
import zipfile

from flask import abort, make_response, render_template, send_file

from tools.phasegrid_codec import EXTENSION, pack as phasegrid_pack

from .auth import login_required
from .documents_core import bp
from .documents_routes_simpleoffice_file import _phasepack_input, _private
from .simpleoffice_file import pack as phasepack_pack

MIME = "application/vnd.simpleoffice.phasegrid"


def _measured(label, encode):
    start = perf_counter()
    packed = encode()
    return label, len(packed), (perf_counter() - start) * 1000


def _rivals(content, filename):
    # Benchmark locally; none of these streams are part of SPG1.
    def zip_archive(method, level):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=method, compresslevel=level) as result:
            result.writestr(filename, content)
        return stream.getvalue()

    profiles = [
        ("ZIP Deflate · 1", zipfile.ZIP_DEFLATED, 1),
        ("ZIP Deflate · 9", zipfile.ZIP_DEFLATED, 9),
        ("ZIP Bzip2 · 9", zipfile.ZIP_BZIP2, 9),
    ]
    rows = []
    for label, method, level in profiles:
        try:
            rows.append(_measured(label, lambda: zip_archive(method, level)))
        except RuntimeError:
            pass  # Some packaged runtimes omit an optional zip backend.
    zstd = shutil.which("zstd")
    if zstd:
        try:
            rows.append(_measured("Zstd · 3", lambda: subprocess.run(
                [zstd, "-q", "--single-thread", "-3", "-c"],
                input=content, capture_output=True, check=True, timeout=5,
            ).stdout))
        except (OSError, subprocess.SubprocessError):
            pass
    return sorted(rows, key=lambda row: (row[1], row[0]))


@bp.get("/<document_id>/phasegrid/compare")
@login_required
def phasegrid_compare(document_id):
    with _phasepack_input(document_id) as (filename, content):
        start = perf_counter()
        archive, profile = phasegrid_pack(content)
        milliseconds = (perf_counter() - start) * 1000
        rivals = _rivals(content, filename)
        classic = _measured("SimpleOffice PhasePack", lambda: phasepack_pack(content, filename))
        return _private(make_response(render_template(
            "documents/phasegrid_compare.html", document_id=document_id, filename=filename,
            original_size=len(content), archive_size=len(archive), ms=milliseconds, profile=profile,
            classic=classic, best=rivals[0] if rivals else None, worst=rivals[-1] if rivals else None,
        )))


@bp.get("/<document_id>/phasegrid/download")
@login_required
def phasegrid_download(document_id):
    with _phasepack_input(document_id) as (filename, content):
        archive, _ = phasegrid_pack(content)
        return _private(send_file(io.BytesIO(archive), mimetype=MIME, as_attachment=True,
                                  download_name=filename + EXTENSION))


@bp.get("/phasegrid/download/offline-decoder.html")
@login_required
def phasegrid_decoder():
    js = Path(__file__).resolve().parents[1] / "static" / "js"
    script = "\n".join((js / name).read_text(encoding="utf-8")
                       for name in ("phasegrid_logger.js", "phasegrid_decoder.js", "phasegrid_offline.js"))
    if "</script" in script.lower():
        abort(500)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    html = (
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; script-src &#39;sha256-'
        + digest + '&#39;; base-uri &#39;none&#39;; form-action &#39;none&#39;">'
        '<title>PhaseGrid offline öffnen</title></head><body><main><h1>PhaseGrid offline öffnen</h1>'
        '<p>Die Datei bleibt auf deinem Gerät. Gespeichert wird erst nach der Prüfung.</p>'
        '<label for="phasegrid-file">PhaseGrid-Datei auswählen</label> '
        '<input type="file" id="phasegrid-file" accept=".phasegrid,application/vnd.simpleoffice.phasegrid">'
        '<p role="status" aria-live="polite" id="phasegrid-state"></p>'
        '<a id="phasegrid-save" hidden download>Original speichern</a>'
        '</main><script>' + script + '</script></body></html>'
    )
    return _private(send_file(io.BytesIO(html.encode()), mimetype="text/html; charset=utf-8",
                              as_attachment=True, download_name="simpleoffice-phasegrid-offline.html"))


@bp.get("/phasegrid/download/offline-bundle.html")
@login_required
def phasegrid_bundle_decoder():
    js = Path(__file__).resolve().parents[1] / "static" / "js"
    script = "\n".join((js / name).read_text(encoding="utf-8")
                       for name in ("phasegrid_logger.js", "phasegrid_decoder.js",
                                    "phasegrid_canvas.js", "phasegrid_canvas_offline.js"))
    if "</script" in script.lower():
        abort(500)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    html = (
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; script-src &#39;sha256-'
        + digest + '&#39;; base-uri &#39;none&#39;; form-action &#39;none&#39;">'
        '<title>PhaseGrid-Mehrdateiarchiv offline öffnen</title></head><body><main>'
        '<h1>PhaseGrid-Mehrdateiarchiv offline öffnen</h1>'
        '<p>Das Archiv bleibt auf deinem Gerät. Du entscheidest, welche Dateien du speicherst.</p>'
        '<label for="canvas-input">PhaseGrid-Mehrdateiarchiv auswählen</label> '
        '<input type="file" id="canvas-input" accept=".phasegrid-bundle,.cvb">'
        '<p role="status" aria-live="polite" id="canvas-state"></p><ul id="canvas-results"></ul>'
        '</main><script>' + script + '</script></body></html>'
    )
    return _private(send_file(io.BytesIO(html.encode()), mimetype="text/html; charset=utf-8",
                              as_attachment=True, download_name="simpleoffice-phasegrid-bundle-offline.html"))

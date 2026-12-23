"""Independent, authenticated SimpleOffice PhasePack downloads and offline tools."""
from __future__ import annotations

import base64
import hashlib
import io
from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore

from flask import abort, g, make_response, redirect, render_template, request, send_file, url_for

from tools.phasegrid_codec import LIMIT as PHASEGRID_LIMIT

from .auth import login_required
from .documents_core import _storage, bp
from .documents_routes_transfer import _transfer_document
from .simpleoffice_file import EXTENSION, LIMIT, MIME, compare, pack, safe_filename


# Compression and its comparison both consume CPU and temporary memory.
_PHASEPACK_SLOT = BoundedSemaphore(1)


@contextmanager
def _phasepack_input(document_id, *, limit=LIMIT, larger_endpoint=None):
    document, stored = _transfer_document(document_id)
    if stored.size < 0:
        abort(404)
    if stored.size > limit:
        if larger_endpoint and stored.size <= PHASEGRID_LIMIT:
            abort(_private(redirect(url_for(larger_endpoint, document_id=document_id))))
        _archive_limit_error(document_id, stored.size, PHASEGRID_LIMIT if larger_endpoint else limit)
    if not _PHASEPACK_SLOT.acquire(blocking=False):
        _archive_busy_error(document_id)
    try:
        yield _read_original(document, stored)
    finally:
        _PHASEPACK_SLOT.release()


def _read_original(document, stored):
    out = io.BytesIO()
    storage = _storage(str(g.user["username"]))
    if stored.size:
        copied = storage.copy_verified_range_to(stored.object_id, out, start=0, length=stored.size)
    else:
        copied = storage.copy_verified_to(stored.object_id, out)
    view = out.getvalue()
    if not copied.ok or copied.value.version != stored.version or len(view) != stored.size:
        abort(404)
    return safe_filename(Path(str(document["last_path"])).name), view


def _private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _archive_busy_error(document_id=None, *, case_id=None):
    abort(_private(make_response(render_template(
        "documents/archive_size_limit.html", document_id=document_id, case_id=case_id, busy=True,
    ), 503)))


def _archive_limit_error(document_id, size, limit, *, is_bundle=False, case_id=None):
    abort(_private(make_response(render_template(
        "documents/archive_size_limit.html", document_id=document_id, case_id=case_id,
        original_size=size, archive_limit_mib=limit // (1024 * 1024), is_bundle=is_bundle,
    ), 413)))


@bp.get("/<document_id>/simpleoffice-file/download")
@login_required
def simpleoffice_file_download(document_id):
    with _phasepack_input(document_id, larger_endpoint="documents.phase_archive_download") as (filename, content):
        archive = pack(content, filename, use_passes=request.args.get("passes") == "1",
                       use_zstd=request.args.get("codec") == "zstd")
        return _private(send_file(io.BytesIO(archive), mimetype=MIME, as_attachment=True,
                                  download_name=filename + EXTENSION))


def _measured_rivals(results):
    uncompressed = {"SimpleOffice PhasePack", "TAR", "ZIP Store"}
    return sorted(((label, size, ms) for label, size, ms in results
                   if label not in uncompressed and size is not None and ms is not None),
                  key=lambda row: (row[1], row[0]))


@bp.get("/<document_id>/simpleoffice-file/compare")
@login_required
def simpleoffice_file_compare(document_id):
    with _phasepack_input(document_id, larger_endpoint="documents.phase_archive_compare") as (filename, content):
        phase_profile = {}
        use_passes = request.args.get("passes") == "1"
        use_zstd = request.args.get("codec") == "zstd"
        results = compare(content, filename, phase_profile=phase_profile, use_passes=use_passes, use_zstd=use_zstd)
        rivals = _measured_rivals(results)
        final_result = next(row for row in results if row[0] == "SimpleOffice PhasePack")
        return _private(make_response(render_template(
            "documents/simpleoffice_file_compare.html", document_id=document_id,
            filename=filename, original_size=len(content), results=results, phase_profile=phase_profile,
            use_passes=use_passes, use_zstd=use_zstd, final_result=final_result, best_rival=rivals[0] if rivals else None,
            worst_rival=rivals[-1] if rivals else None,
        )))


@bp.get("/simpleoffice-file/download/offline-decoder.html")
@login_required
def simpleoffice_file_decoder():
    # A standalone, inert tool served as an attachment. The bytes embedded
    # here are app code only; no document, user, session or server metadata.
    js = Path(__file__).resolve().parents[1] / "static" / "js"
    vendor = js / "vendor"
    license_text = (vendor / "fzstd-0.1.1.LICENSE").read_text(encoding="utf-8")
    script = ("/*\n" + license_text + "\n*/\n"
              + (vendor / "fzstd-0.1.1.js").read_text(encoding="utf-8") + ";\n"
              + (js / "simpleoffice_file_decoder.js").read_text(encoding="utf-8"))
    if "</script" in script.lower():
        abort(500)
    script_hash = hashlib.sha256(script.encode("utf-8"))
    digest = base64.b64encode(script_hash.digest()).decode("ascii")
    revision = script_hash.hexdigest()[:12]
    html = (
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \x27none\x27; script-src \x27sha256-'
        + digest + '\x27; base-uri \x27none\x27; form-action \x27none\x27">'
        '<title>SimpleOffice PhasePack offline öffnen</title></head><body><main><h1>SimpleOffice PhasePack offline öffnen</h1>'
        f'<p>Entpacker-Kennung: <code id="sof-revision">{revision}</code></p>'
        '<p>Archiv auswählen. Es wird auf diesem Gerät geprüft und entpackt, ohne Upload.</p>'
        '<label for="sof-archive">SimpleOffice-Datei</label> '
        '<input type="file" id="sof-archive" accept=".simpleoffice-phasepack,application/vnd.simpleoffice.phasepack">'
        '<p role="status" id="sof-status"></p><a id="sof-result" hidden download>Original speichern</a>'
        '</main><script>' + script + '</script></body></html>'
    )
    return _private(send_file(io.BytesIO(html.encode("utf-8")), mimetype="text/html; charset=utf-8",
                              as_attachment=True, download_name=f"simpleoffice-phasepack-offline-{revision}.html"))

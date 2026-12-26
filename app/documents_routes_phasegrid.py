"""Authenticated, opt-in PhaseGrid document archive and offline decoder."""
from __future__ import annotations

from collections import Counter
from math import log2

import base64
import hashlib
import io
import platform
import re
from pathlib import Path
from time import perf_counter
import shutil
import subprocess
import sys
import zipfile

from flask import abort, g, jsonify, make_response, render_template, request, send_file, session

from tools.phasegrid_canvas import name_key, names_ok, pack_bundle
from tools.phasegrid_codec import EXTENSION, pack as phasegrid_pack, unpack as phasegrid_unpack

from . import phase_archive, phase_archive_stream
from .access_control import has_feature, is_admin
from .auth import login_required
from .db import get_db
from .documents_core import bp, _storage
from .documents_routes_simpleoffice_file import (
    _PHASEPACK_SLOT, _archive_busy_error, _archive_limit_error, _phasepack_input, _private, _read_original,
)
from .documents_routes_transfer import _transfer_document
from .simpleoffice_file import compare as phasepack_compare, pack as phasepack_pack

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
    zstd = _zstd_profile(content, 3)
    if zstd[1] is not None:
        rows.append(zstd)
    return sorted(rows, key=lambda row: (row[1], row[0]))


def _zstd_profile(content, level):
    label = f"Zstd · {level}"
    binary = shutil.which("zstd")
    if binary:
        try:
            start = perf_counter()
            packed = subprocess.run(
                [binary, "-q", "--single-thread", f"-{level}", "-c"],
                input=content, capture_output=True, check=True, timeout=5,
            ).stdout
            elapsed = (perf_counter() - start) * 1000
            # As with the 7-Zip benchmark, only rank a verified archive;
            # decoding time is not part of the encoding measurement.
            if packed:
                restored = subprocess.run(
                    [binary, "-q", "-d", "-c"], input=packed,
                    capture_output=True, check=True, timeout=5,
                ).stdout
                if restored == content:
                    return label, len(packed), elapsed
        except (OSError, subprocess.SubprocessError):
            pass
    return label, None, None


def _analysis_rivals(content, filename, mode, *, measured_phasepack=None):
    if mode == "deep":
        rows = (phasepack_compare(content, filename) if measured_phasepack is None
                else phasepack_compare(content, filename, include_phasepack=False))
        classic = measured_phasepack or next(row for row in rows if row[0] == "SimpleOffice PhasePack")
        rows = [row for row in rows if row[0] != "SimpleOffice PhasePack"]
        rows.extend(_zstd_profile(content, level) for level in (3, 9, 19))
    else:
        classic = measured_phasepack or _measured("SimpleOffice PhasePack", lambda: phasepack_pack(content, filename))
        rows = _rivals(content, filename)
        if mode == "standard":
            if not any(row[0] == "Zstd · 3" for row in rows):
                rows.append(("Zstd · 3", None, None))
            rows.append(_zstd_profile(content, 9))
    return classic, sorted(rows, key=lambda row: (row[1] is None, row[1] or 0, row[0]))


def _packer_host():
    if hasattr(sys, "getandroidapilevel"):
        return "android"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        try:
            debian = platform.freedesktop_os_release().get("ID") == "debian"
        except OSError:
            debian = False
        if debian:
            container = Path("/.dockerenv").exists() or Path("/run/.containerenv").exists()
            return "container" if container else "debian"
    return "manual"


def _packer_setup():
    missing = []
    if not shutil.which("zstd"):
        missing.append(("Zstd", "zstd", "zstd", "https://github.com/facebook/zstd/releases"))
    if not (shutil.which("7zz") or shutil.which("7z")):
        missing.append(("7-Zip", "7zip", "sevenzip", "https://www.7-zip.org/download.html"))
    if not missing:
        return None
    target = _packer_host() if is_admin(g.user) else "admin"
    return {"missing": missing, "target": target,
            "packages": " ".join(tool[2 if target == "macos" else 1] for tool in missing)}


def _analysis_details(content, archive, candidates):
    counts = Counter(content)
    n = len(content)
    entropy = -sum((count / n) * log2(count / n) for count in counts.values()) if n else 0.0
    return {"symbols": len(counts), "entropy": entropy, "candidates": candidates,
            "verified": phasegrid_unpack(archive) == content}


@bp.route("/<document_id>/phasegrid/compare", methods=["GET", "POST"])
@login_required
def phasegrid_compare(document_id):
    mode = request.form.get("analysis_mode") if request.method == "POST" else "quick"
    if mode not in {"quick", "standard", "deep"}:
        abort(400)
    with _phasepack_input(document_id) as (filename, content):
        candidates = [] if mode != "quick" else None
        start = perf_counter()
        archive, profile = phasegrid_pack(content, trace=candidates)
        milliseconds = (perf_counter() - start) * 1000
        classic, rivals = _analysis_rivals(content, filename, mode)
        ranked = [row for row in rivals if row[1] is not None and row[0] not in {"TAR", "ZIP Store"}]
        details = _analysis_details(content, archive, candidates) if candidates is not None else None
        return _private(make_response(render_template(
            "documents/phasegrid_compare.html", document_id=document_id, filename=filename,
            original_size=len(content), archive_size=len(archive), archive_sha256=hashlib.sha256(archive).hexdigest(),
            ms=milliseconds, profile=profile,
            classic=classic, rivals=rivals, best=ranked[0] if ranked else None, worst=ranked[-1] if ranked else None,
            mode=mode, details=details, packer_setup=_packer_setup(),
        )))


@bp.get("/<document_id>/phasegrid/download")
@login_required
def phasegrid_download(document_id):
    with _phasepack_input(document_id) as (filename, content):
        archive, _ = phasegrid_pack(content)
        return _private(send_file(io.BytesIO(archive), mimetype=MIME, as_attachment=True,
                                  download_name=filename + EXTENSION))


def _unified_source(document_id):
    """Select the authorized exact revision before choosing the bounded path."""
    document, stored = _transfer_document(document_id)
    if stored.size < 0:
        abort(404)
    if stored.size > phase_archive_stream.LARGE_RAW_LIMIT:
        _archive_limit_error(document_id, stored.size, phase_archive_stream.LARGE_RAW_LIMIT)
    return document, stored


def _current_large_source(document_id, actor, actor_id, auth_version):
    # The user or feature permission may change while large storage is read.
    current = get_db().execute(
        "SELECT id, username, is_admin, is_disabled, auth_version FROM user WHERE id = ?", (actor_id,),
    ).fetchone()
    if (current is None or current["username"] != actor or current["auth_version"] != auth_version
            or not has_feature(current, "documents")):
        abort(403)
    document, stored = _transfer_document(document_id)
    return stored, str(document.get("sha256") or "")


def _large_changed(document_id):
    return _private(make_response(render_template(
        "documents/phasegrid_download_changed.html", document_id=document_id, unified=True,
    ), 409))


def _large_archive(document_id, document, stored):
    actor = str(g.user["username"])
    actor_id, auth_version = g.user["id"], session.get("auth_version")
    filename = Path(str(document["last_path"])).name
    digest = str(document.get("sha256") or "")
    try:
        # Stage via existing actor-specific storage, not a document path.
        return phase_archive_stream.prepare_verified_large_raw(
            _storage(actor), stored, sha256=digest, filename=filename,
            revalidate=lambda: _current_large_source(document_id, actor, actor_id, auth_version),
        )
    except phase_archive_stream.LargeRawBusy:
        _archive_busy_error(document_id)
    except ValueError:
        abort(_large_changed(document_id))
    except OSError:
        _archive_busy_error(document_id)


class _LargeArchiveDelivery:
    """Close the independent staging lease on EOF, failure or WSGI close."""

    def __init__(self, lease):
        self.lease = lease

    def __iter__(self):
        return self

    def __next__(self):
        try:
            chunk = self.lease.read(phase_archive_stream.CHUNK_BYTES)
        except BaseException:
            self.close()
            raise
        if chunk:
            return chunk
        self.close()
        raise StopIteration

    def close(self):
        self.lease.close()


def _large_archive_response(lease):
    # Use send_file only to construct the normal safe attachment headers.
    # Explicit bounded iterator owns the lease irrespective of the WSGI
    # server's file wrapper. HEAD and client disconnect close it as well.
    try:
        response = send_file(lease, mimetype=phase_archive.MIME, as_attachment=True,
                             download_name=lease.info.filename + phase_archive.EXTENSION,
                             conditional=False, etag=False)
        response.response = _LargeArchiveDelivery(lease)
        response.content_length = lease.info.archive_size
        response.call_on_close(lease.close)
        return _private(response)
    except BaseException:
        lease.close()
        raise


def _large_comparison(document_id, document, stored):
    started = perf_counter()
    with _large_archive(document_id, document, stored) as lease:
        info = lease.info
        milliseconds = (perf_counter() - started) * 1000
        response = _private(make_response(render_template(
            "documents/phase_archive_large_compare.html", document_id=document_id,
            info=info, milliseconds=milliseconds,
        )))
        # Also recheck after rendering metadata before delivering the page.
        current_stored, current_sha256 = _current_large_source(
            document_id, str(g.user["username"]), g.user["id"], session.get("auth_version"))
        if current_stored != stored or current_sha256 != info.original_sha256:
            return _large_changed(document_id)
        return response


@bp.route("/<document_id>/phasegrid/archive/compare", methods=["GET", "POST"])
@login_required
def phase_archive_compare(document_id):
    mode = request.form.get("analysis_mode") if request.method == "POST" else "quick"
    if mode not in {"quick", "standard", "deep"}:
        abort(400)
    document, stored = _unified_source(document_id)
    if stored.size > phase_archive.SINGLE_LIMIT:
        return _large_comparison(document_id, document, stored)
    with _phasepack_input(document_id, limit=phase_archive.SINGLE_LIMIT) as (filename, content):
        trace = [] if mode != "quick" else None
        start = perf_counter()
        archive, report = phase_archive.pack(content, filename, trace=trace)
        milliseconds = (perf_counter() - start) * 1000
        _, rivals = _analysis_rivals(content, filename, mode, measured_phasepack=(
            "PhasePack", report["sizes"].get("phasepack"), report["milliseconds"].get("phasepack"),
        ))
        ranked = [row for row in rivals if row[1] is not None and row[0] not in {"TAR", "ZIP Store"}]
        return _private(make_response(render_template(
            "documents/phase_archive_compare.html", document_id=document_id, filename=filename, mode=mode,
            original_size=len(content), archive_size=len(archive), archive_sha256=hashlib.sha256(archive).hexdigest(),
            milliseconds=milliseconds, report=report, rivals=rivals, trace=trace,
            phasegrid_frame_overhead=report["sizes"]["phasegrid"] - report["grid"]["archive_size"],
            best=ranked[0] if ranked else None, worst=ranked[-1] if ranked else None,
            packer_setup=_packer_setup(),
        )))


@bp.get("/<document_id>/phasegrid/archive")
@login_required
def phase_archive_download(document_id):
    document, stored = _unified_source(document_id)
    if stored.size > phase_archive.SINGLE_LIMIT:
        return _large_archive_response(_large_archive(document_id, document, stored))
    with _phasepack_input(document_id, limit=phase_archive.SINGLE_LIMIT) as (filename, content):
        archive, _ = phase_archive.pack(content, filename)
        return _archive_response(filename, archive)


def _archive_response(filename, archive):
    return _private(send_file(io.BytesIO(archive), mimetype=phase_archive.MIME, as_attachment=True,
                              download_name=filename + phase_archive.EXTENSION))


@bp.post("/<document_id>/phasegrid/download-measured")
@login_required
def phasegrid_download_measured(document_id):
    """Return only the archive measured by this comparison, never a newer one."""
    unified = request.form.get("format") == "unified"
    if unified:
        document, stored = _unified_source(document_id)
        if stored.size > phase_archive.SINGLE_LIMIT:
            expected = request.form.get("archive_sha256", "")
            if not re.fullmatch(r"[a-f0-9]{64}", expected):
                abort(400)
            lease = _large_archive(document_id, document, stored)
            if lease.info.archive_sha256 != expected:
                lease.close()
                return _large_changed(document_id)
            return _large_archive_response(lease)
    input_options = {"limit": phase_archive.SINGLE_LIMIT} if unified else {}
    with _phasepack_input(document_id, **input_options) as (filename, content):
        expected = request.form.get("archive_sha256", "")
        if not re.fullmatch(r"[a-f0-9]{64}", expected):
            abort(400)
        archive, _ = phase_archive.pack(content, filename) if unified else phasegrid_pack(content)
        if hashlib.sha256(archive).hexdigest() != expected:
            return _private(make_response(render_template(
                "documents/phasegrid_download_changed.html", document_id=document_id, unified=unified,
            ), 409))
        return _archive_response(filename, archive)


@bp.get("/phasegrid/download/unified-offline.html")
@login_required
def phase_archive_decoder():
    js = Path(__file__).resolve().parents[1] / "static" / "js"
    vendor = js / "vendor"
    license_text = (vendor / "fzstd-0.1.1.LICENSE").read_text(encoding="utf-8")
    script = "/*\n" + license_text + "\n*/\n" + (vendor / "fzstd-0.1.1.js").read_text(encoding="utf-8") + ";\n"
    script += "\n".join((js / name).read_text(encoding="utf-8") for name in (
        "phasegrid_logger.js", "phasegrid_decoder.js", "simpleoffice_file_decoder.js",
        "phasegrid_canvas.js", "phase_archive.js", "phasegrid_canvas_offline.js",
    ))
    if "</script" in script.lower():
        abort(500)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode("ascii")
    language = "en" if g.language == "en" else "de"
    if language == "en":
        title = "Open a PhaseGrid archive offline"
        help_text = "Open current PhaseGrid archives and older PhasePack and PhaseGrid files. Your files stay on this device."
        pick = "Choose archive"
        cancel = "Cancel verification"
    else:
        title = "PhaseGrid-Archiv offline öffnen"
        help_text = "Neue PhaseGrid-Archive und bisherige PhasePack- und PhaseGrid-Dateien lassen sich hier öffnen. Die Dateien bleiben auf deinem Gerät."
        pick = "Archiv auswählen"
        cancel = "Prüfung abbrechen"
    html = (
        f'<!doctype html><html lang="{language}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; script-src &#39;sha256-'
        + digest + '&#39;; base-uri &#39;none&#39;; form-action &#39;none&#39;">'
        f'<title>{title}</title></head><body><main>'
        f'<h1>{title}</h1><p>{help_text}</p>'
        f'<label for="canvas-input">{pick}</label> '
        '<input type="file" id="canvas-input" accept=".phasegrid,.phasegrid-bundle,.cvb,.simpleoffice-phasepack">'
        f'<button type="button" id="canvas-cancel" hidden>{cancel}</button>'
        '<p role="status" aria-live="polite" id="canvas-state"></p><ul id="canvas-results"></ul>'
        '</main><script>' + script + '</script></body></html>'
    )
    return _private(send_file(io.BytesIO(html.encode()), mimetype="text/html; charset=utf-8",
                              as_attachment=True, download_name="simpleoffice-phasegrid-unified-offline.html"))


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


@bp.post("/phasegrid/bundle/download")
@login_required
def phasegrid_bundle_download():
    # The caller selects only existing document identities, never paths.
    if not request.is_json or request.content_length is None or request.content_length > 4096:
        abort(400)
    payload = request.get_json(silent=True)
    ids = payload.get("ids") if isinstance(payload, dict) else None
    if (not isinstance(ids, list) or not 2 <= len(ids) <= 8
            or any(not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", key) for key in ids)
            or len(set(ids)) != len(ids)):
        abort(400)

    # Resolve rights and reject mixed selections before copying any file bytes.
    resolved = [_transfer_document(key) for key in ids]
    if any(stored.size < 0 for _, stored in resolved):
        abort(404)
    total = sum(stored.size for _, stored in resolved)
    if total > phase_archive.LIMIT:
        _archive_limit_error(None, total, phase_archive.LIMIT, is_bundle=True)
    names = [str(doc["last_path"]).rsplit("/", 1)[-1] for doc, _ in resolved]
    if not all(names_ok(name) for name in names) or len({name_key(name) for name in names}) != len(names):
        return _private(jsonify(error="file_names")), 409
    if not _PHASEPACK_SLOT.acquire(blocking=False):
        _archive_busy_error()
    try:
        # Keep names as displayed, but don't export internal paths or metadata.
        entries = [(name, _read_original(doc, stored)[1], b"")
                   for name, (doc, stored) in zip(names, resolved, strict=True)]
        unified = request.headers.get("Accept") == phase_archive.MIME
        archive, mode = phase_archive.pack_bundle(entries) if unified else pack_bundle(entries)
        original_size = sum(len(raw) for _, raw, _ in entries)
    finally:
        _PHASEPACK_SLOT.release()
    response = send_file(
        io.BytesIO(archive), as_attachment=True,
        mimetype=phase_archive.MIME if unified else "application/vnd.simpleoffice.phasegrid-bundle",
        download_name="simpleoffice.phasegrid" if unified else "simpleoffice.phasegrid-bundle",
    )
    response.headers["X-PhaseGrid-Mode"] = mode
    response.headers["X-PhaseGrid-Original-Bytes"] = str(original_size)
    return _private(response)

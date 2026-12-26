"""Bind rendered Reader search pages to the exact authorized PDF version."""
from __future__ import annotations

from flask import abort, request

from .reading_store import reader_version


def versioned_pdf_preview(document, suffix, lookup_document, serve_media, as_attachment):
    """Reuse the ordinary verified response and reject concurrent replacements."""
    versions = request.args.getlist("reader_version")
    if suffix != ".pdf" or len(versions) != 1 or len(versions[0]) > 256:
        abort(400)
    if reader_version(document) != versions[0]:
        abort(409)
    response = serve_media(document, as_attachment=as_attachment)
    try:
        # The existing media helper stages the verified response before sending
        # bytes; close it (including a Range response) if the source moved.
        if reader_version(lookup_document(str(document["document_id"]))) != versions[0]:
            abort(409)
    except Exception:
        response.close()
        raise
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

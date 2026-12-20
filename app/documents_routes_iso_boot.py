"""Private, read-only ISO boot layout preview for an existing document."""
from __future__ import annotations

import re
from io import BytesIO
from threading import BoundedSemaphore

from flask import abort, g, make_response, render_template, request

from .access_control import is_admin
from .auth import login_required
from .documents_core import _storage, bp
from .documents_routes_transfer import _transfer_document
from .iso_boot_preview import IsoMetadataBuffer, UnsupportedIso, inspect_iso

_LIMIT = 1024 * 1024 * 1024
_SLOT = BoundedSemaphore(1)
_DIGEST = re.compile(r"[a-f0-9]{64}")



def _result(document_id, status, code=200, *, preview=None, version=""):
    response = make_response(render_template(
        "documents/iso_boot_preview.html", document_id=document_id,
        status=status, preview=preview, version=version,
    ), code)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@bp.post("/<document_id>/iso-boot/preview")
@login_required
def iso_boot_preview(document_id):
    if not is_admin(g.user):
        abort(403)
    document, stored = _transfer_document(document_id)
    if not str(document["last_path"]).lower().endswith(".iso"):
        abort(404)
    expected = request.form.get("expected_sha256", "")
    if not _DIGEST.fullmatch(expected) or expected != document.get("sha256"):
        return _result(document_id, "changed", 409)
    if stored.size > _LIMIT:
        return _result(document_id, "large", 413)
    if not _SLOT.acquire(blocking=False):
        return _result(document_id, "busy", 503)
    try:
        # Verify the original in one streaming pass. Retain only the
        # prefix used by the bounded parser; never spool plaintext to disk.
        with BytesIO() as snapshot:
            target = IsoMetadataBuffer(stored.size, snapshot)
            copied = _storage(str(g.user["username"])).copy_verified_to(stored.object_id, target)
            if (not copied.ok or copied.value.version != stored.version
                    or copied.value.size != stored.size or target.remaining):
                return _result(document_id, "changed", 409)
            preview = inspect_iso(snapshot, stored.size)
        latest_document, latest = _transfer_document(document_id)
        if latest.version != stored.version or latest_document.get("sha256") != expected:
            return _result(document_id, "changed", 409)
        return _result(document_id, "checked", preview=preview, version=expected)
    except UnsupportedIso:
        return _result(document_id, "unsupported", 422)
    except OSError:
        return _result(document_id, "busy", 503)
    finally:
        _SLOT.release()

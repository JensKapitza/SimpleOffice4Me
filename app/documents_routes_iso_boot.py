"""Private, read-only ISO boot layout preview for an existing document."""
from __future__ import annotations

import re
import shutil
import tempfile
from threading import BoundedSemaphore

from flask import abort, g, make_response, render_template, request

from .access_control import is_admin
from .auth import login_required
from .documents_core import _storage, bp
from .documents_routes_transfer import _transfer_document
from .iso_boot_preview import UnsupportedIso, inspect_iso

_LIMIT = 1024 * 1024 * 1024
_SLOT = BoundedSemaphore(1)
_DIGEST = re.compile(r"[a-f0-9]{64}")


class _BoundedTarget:
    def __init__(self, file, size):
        self.file = file
        self.remaining = size

    def write(self, block):
        if len(block) > self.remaining:
            raise OSError("ISO changed size during preview")
        count = self.file.write(block)
        self.remaining -= count
        return count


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
        # Copy and verify exactly once; repeated verified-range operations
        # hash the entire object on some storage backends.
        with tempfile.TemporaryFile(mode="w+b") as snapshot:
            room = shutil.disk_usage(tempfile.gettempdir()).free
            if room < stored.size + 32 * 1024 * 1024:
                return _result(document_id, "busy", 503)
            target = _BoundedTarget(snapshot, stored.size)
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

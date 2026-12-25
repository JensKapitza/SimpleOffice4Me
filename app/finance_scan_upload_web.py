"""Read-only upload preview bound to a selected intake template revision."""
from __future__ import annotations

import re

from flask import abort, g, make_response, render_template, request, session

from .access_control import has_feature
from .db import get_db
from .finance_scan_group_rules import apply_group_examples
from .finance_scan_profiles import FolderScanProfiles
from .finance_scan_sample import (
    render_uploaded_scan_sample, ScanPreviewError, SCAN_PHOTO_MAX_PIXELS, SCAN_SAMPLE_LIMIT_BYTES,
)


_SELECTION = re.compile(r"[0-9a-f]{32}:[1-9][0-9]?:[0-9a-f]{64}", re.ASCII)


def _template_token(target, revision):
    return f"{target.folder_id}:{revision.version}:{revision.digest}"


def preview_uploaded_statement(owner, root, maximum, private_response):
    profiles = FolderScanProfiles(root)
    limit = min(maximum, SCAN_SAMPLE_LIMIT_BYTES)

    def options():
        folders, choices = [], []
        for target in profiles.targets(owner):
            revision = profiles.read(owner, target.folder_id, target.folder_id)
            folders.append((target, revision.version if revision else 0))
            if revision:
                choices.append((_template_token(target, revision), target, revision))
        return folders, choices

    def check_actor():
        actor = get_db().execute(
            "SELECT id, username, is_admin, is_disabled, auth_version FROM user WHERE id = ?", (g.user["id"],),
        ).fetchone()
        if (actor is None or actor["username"] != g.user["username"]
                or actor["auth_version"] != session.get("auth_version")
                or not has_feature(actor, "contacts")):
            message = "Access denied." if g.language == "en" else "Zugriff verweigert."
            abort(private_response(make_response(message, 403)))

    def show(*, result=None, error="", status=200, applied=None, photo_source=False, selection=""):
        check_actor()
        try:
            folders, choices = options()
        except (OSError, ValueError):
            folders, choices = [], []
            error = error or "profiles"
            if selection:
                result, applied, selection, status = None, None, "", 503
        if selection and not any(token == selection for token, _, _ in choices):
            result, applied, selection, error, status = None, None, "", "profile_changed", 409
        check_actor()
        response = private_response(make_response(
            render_template("finance/scan_sample.html", result=result, error=error, folders=folders,
                            upload_profiles=choices, selected_upload_profile=selection,
                            applied=applied, photo_source=photo_source,
                            live_camera_allowed=status == 200,
                            photo_max_bytes=limit, photo_max_pixels=SCAN_PHOTO_MAX_PIXELS), status,
        ))
        check_actor()
        # Only the rendered, authorized upload preview offers live camera
        # capture. The central policy also requires this exact endpoint.
        if response.status_code == 200:
            g.finance_scan_camera_ready = True
        return response

    if request.method == "GET":
        return show()
    photo_source = set(request.files) == {"photo"}
    field = "photo" if photo_source else "sample"
    files = request.files.getlist(field)
    pages = request.form.getlist("page")
    if len(files) != 1 or len(pages) > 1 or set(request.files) != {field}:
        return show(error="invalid", status=400)
    selections = request.form.getlist("compare_folder")
    if len(selections) > 1:
        return show(error="invalid", status=400)
    selection = selections[0] if selections else ""
    comparison = None
    if selection:
        if not _SELECTION.fullmatch(selection):
            return show(error="invalid", status=400)
        try:
            _, choices = options()
        except (OSError, ValueError):
            return show(error="profiles", status=503)
        comparison = next((choice for choice in choices if choice[0] == selection), None)
        if comparison is None:
            folder_id = selection.split(":", 1)[0]
            is_known = any(target.folder_id == folder_id for _, target, _ in choices)
            return show(error="profile_changed" if is_known else "unknown_profile", status=409 if is_known else 404)

    upload = files[0]
    page_value = pages[0] if pages else "1"
    if upload is None or not upload.filename or not (
        page_value.isascii() and page_value.isdecimal() and len(page_value) <= 3
        and 1 <= int(page_value) <= 100
    ):
        return show(error="invalid", status=400)
    try:
        sample = render_uploaded_scan_sample(upload.stream, page_value, photo_source=photo_source,
                                             limit=limit, language=g.language)
    except ScanPreviewError as exc:
        return show(error=exc.code, status=exc.status)

    check_actor()
    applied = None
    if comparison:
        _, target, revision = comparison
        try:
            current = profiles.read(owner, target.folder_id, target.folder_id)
        except (OSError, ValueError):
            return show(error="profiles", status=503)
        if current != revision:
            return show(error="profile_changed", status=409)
        applied = (target.label, revision.version, apply_group_examples(revision.layout, sample.regions))
    return show(result=sample, applied=applied, photo_source=photo_source, selection=selection)

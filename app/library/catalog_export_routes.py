"""Authenticated private catalog download."""
from flask import abort, jsonify, request

from ..access_control import is_admin
from ..auth import login_required
from .catalog_export import owned_book_catalog
from .routes import _actor, _root, bp


@bp.after_request
def protect_owned_catalog_download(response):
    if request.endpoint == "library.export_owned_books_json":
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@bp.get("/export/own-books.json")
@login_required
def export_owned_books_json():
    """Download only the current administrator's own book records."""
    if not is_admin():
        abort(403)
    response = jsonify(owned_book_catalog(_root(), _actor()))
    response.headers["Content-Disposition"] = 'attachment; filename="simpleoffice-own-books.json"'
    return response

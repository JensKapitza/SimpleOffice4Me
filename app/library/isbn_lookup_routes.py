"""Look up a selected ISBN only in the existing local library."""
from flask import abort, current_app, make_response, render_template, request

from ..auth import login_required
from ..inventory_metadata import optional_search_isbn
from ..object_store import ObjectStore
from .catalog import _is_book
from .routes import bp

_DISPLAY_LIMIT = 20


def _matching_books(rows, isbn):
    matches = []
    for row in rows:
        if not _is_book(row):
            continue
        fields = row.get("fields") or {}
        value = fields.get("isbn") or row.get("identifier")
        if optional_search_isbn(value) == isbn:
            matches.append({
                "object_id": row["object_id"], "name": row["name"],
                "display_id": row["display_id"] if row.get("sequence_id") else "",
            })
            if len(matches) > _DISPLAY_LIMIT:
                break
    return matches


@bp.post("/isbn-lookup")
@login_required
def isbn_lookup():
    raw = request.form.getlist("isbn")
    if len(raw) != 1 or len(raw[0]) > 25 or not (isbn := optional_search_isbn(raw[0])):
        abort(400)
    objects = ObjectStore(current_app.config["DOCUMENT_ROOT"])
    matches = _matching_books(objects.objects(migrate_legacy=False), isbn)
    response = make_response(render_template("library/isbn_lookup.html", isbn=isbn,
                             matches=matches[:_DISPLAY_LIMIT], limited=len(matches) > _DISPLAY_LIMIT))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response

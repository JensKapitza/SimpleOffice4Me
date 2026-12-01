"""Navigation between an inventory object and its private evidence report."""

from flask import current_app, g, request, url_for


def lot_evidence_context() -> bool:
    return bool(request.args.get("lot_evidence") == "1" and g.user["is_admin"]
                and "library.lot_financial_evidence" in current_app.view_functions)


def object_document_target(object_id: str) -> str:
    if lot_evidence_context():
        return url_for("documents.object_detail", object_id=object_id, lot_evidence=1, _anchor="object-documents")
    return url_for("documents.object_detail", object_id=object_id)

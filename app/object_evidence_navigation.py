"""Read document links and navigate between an object and its private evidence report."""

from flask import current_app, g, request, url_for


def lot_evidence_context() -> bool:
    return bool(request.args.get("lot_evidence") == "1" and g.user["is_admin"]
                and "library.lot_financial_evidence" in current_app.view_functions)


def object_document_target(object_id: str) -> str:
    if lot_evidence_context():
        return url_for("documents.object_detail", object_id=object_id, lot_evidence=1, _anchor="object-documents")
    return url_for("documents.object_detail", object_id=object_id)


def attached_object_documents(store, document_ids):
    """Keep broken links visible without turning a missing file into a page error."""
    attached = []
    for document_id in document_ids:
        try:
            attached.append(store.get_document(document_id))
        except ValueError:
            attached.append({"document_id": document_id, "last_path": "[Dokument fehlt]"})
    return attached

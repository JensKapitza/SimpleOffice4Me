"""Request-scoped visibility for canonical EÜR originals."""

from flask import g, has_request_context

from .document_store import DocumentStore
from .safe_paths import SAFE_DOCUMENT_ID


def receipt_original_visible(documents: DocumentStore, original: dict) -> bool:
    """Check the saved original, not a document identifier supplied by a caller."""
    if not has_request_context():
        return False
    user = g.get("user")
    try:
        username, is_admin = user["username"], user["is_admin"]
    except (IndexError, KeyError, TypeError):
        return False
    if not isinstance(username, str) or not username or username.strip() != username:
        return False
    if type(is_admin) not in (bool, int) or is_admin not in (0, 1):
        return False
    document_id = original.get("document_id")
    digest = original.get("document_sha256")
    if not isinstance(document_id, str) or not SAFE_DOCUMENT_ID.fullmatch(document_id) or not digest:
        return False
    try:
        # The canonical store applies the current request actor's document policy.
        document = documents.get_document(document_id)
    except (OSError, ValueError):
        return False
    return bool(document.get("document_id") == document_id and document.get("sha256") == digest
                and not document.get("deleted_at") and document.get("system_state") != "webdav_deleted")

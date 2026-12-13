"""Versioned portable catalog projection for explicitly owned books."""
from uuid import UUID

from ..object_store import ObjectStore
from .catalog import _is_book
from .store import LibraryStore

CATALOG_VERSION = 3
_METADATA_V1_V2 = ("isbn", "authors", "publisher", "year", "language", "genre",
             "series", "series_number", "handwritten_title")
_METADATA = (*_METADATA_V1_V2, "page_count")
_IDENTITIES = ("library_work_id", "library_edition_id", "library_copy_id")


def _identities(fields):
    result = {}
    for key in _IDENTITIES:
        value = fields.get(key)
        if isinstance(value, str) and len(value) == 36:
            try:
                result[key] = str(UUID(value))
            except ValueError:
                continue
    return result


def owned_book_catalog(root, actor):
    """Read only: no synthetic identities are written to existing inventory."""
    books = sorted((item for item in ObjectStore(root).iter_owned_inventory(actor) if _is_book(item)),
                   key=lambda item: item["object_id"])
    paths = LibraryStore(root).owned_assignment_paths(actor, {item["object_id"] for item in books})
    records = []
    for item in books:
        object_id = item["object_id"]
        fields = item.get("fields") or {}
        metadata = {key: fields[key] for key in _METADATA if isinstance(fields.get(key), str) and fields[key]}
        if "isbn" not in metadata and "isbn" in {str(tag).casefold() for tag in item.get("tags", ())}:
            if isinstance(identifier := item.get("identifier"), str) and identifier:
                metadata["isbn"] = identifier
        record = {"source_id": object_id, "title": item["name"], "metadata": metadata,
                  "identities": _identities(fields)}
        if isinstance(description := item.get("description"), str) and description:
            record["description"] = description
        # Never publish a denormalized location when an ACL-restricted
        # canonical assignment exists; an unassigned legacy row is distinct.
        path = paths.get(object_id, item.get("location", ""))
        if path:
            record["location"] = path
        records.append(record)
    return {"format": "simpleoffice.library.owned-catalog", "version": CATALOG_VERSION, "books": records}

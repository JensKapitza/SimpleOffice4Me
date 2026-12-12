"""Bounded, read-only duplicate lookup for folder-import previews."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from contextlib import closing
from time import monotonic

from .chat_access import CHAT_ATTRIBUTE, PRIVATE_VISIBILITY, is_private_chat_document
from .mail_document_access import private_mail_document
from .safe_paths import SAFE_DOCUMENT_ID, open_file_under


# Preview is advisory: never read unbounded catalog metadata in one request.
MAX_PREVIEW_METADATA_BYTES = 4 * 1024 * 1024
MAX_PREVIEW_TOTAL_METADATA_BYTES = 64 * 1024 * 1024
MAX_PREVIEW_SCAN_SECONDS = 3
PREVIEW_SQLITE_PROGRESS_STEPS = 1000


def _unique_metadata_keys(pairs):
    """Reject ambiguous JSON before interpreting document visibility."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate document metadata key")
        result[key] = value
    return result


def preview_content_hashes(store, limit: int) -> tuple[set[tuple[str, int]], bool]:
    """Return shared hash/size pairs or unknown without initializing or repairing storage."""
    known: set[tuple[str, int]] = set()
    remaining_bytes = MAX_PREVIEW_TOTAL_METADATA_BYTES
    deadline = monotonic() + MAX_PREVIEW_SCAN_SECONDS
    try:
        index = store.index_path
        if not index.is_file() or index.resolve(strict=True) != index:
            return set(), True
        index.relative_to(store.root)
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.execute("PRAGMA query_only=ON")
            db.set_progress_handler(lambda: int(monotonic() >= deadline), PREVIEW_SQLITE_PROGRESS_STEPS)
            rows = db.execute(
                """SELECT listing.document_id, listing.path, scan.sha256, scan.size
                   FROM document_listing AS listing
                   LEFT JOIN scan_file AS scan ON scan.relative_path = listing.path
                       AND scan.document_id = listing.document_id
                   ORDER BY listing.document_id LIMIT ?""",
                (limit + 1,),
            )
            for position, (document_id, indexed_path, indexed_digest, indexed_size) in enumerate(rows):
                if monotonic() >= deadline:
                    raise TimeoutError("folder preview scan deadline exceeded")
                if position == limit:
                    return set(), True
                if not isinstance(document_id, str) or not SAFE_DOCUMENT_ID.fullmatch(document_id):
                    raise ValueError("invalid document index entry")
                path = store.documents / f"{document_id}.json"
                read_limit = min(MAX_PREVIEW_METADATA_BYTES, remaining_bytes)
                with open_file_under(store.root, path.relative_to(store.root)) as source:
                    raw = source.read(read_limit + 1)
                if len(raw) > read_limit:
                    raise ValueError("folder preview metadata budget exceeded")
                remaining_bytes -= len(raw)
                metadata = json.loads(raw, object_pairs_hook=_unique_metadata_keys)
                if not isinstance(metadata, dict) or metadata.get("document_id") != document_id:
                    raise ValueError("invalid document metadata")
                # A shared-library preview must not reveal private mail or chat
                # attachment existence, even by a single boolean hash match.
                if private_mail_document(metadata) or is_private_chat_document(metadata):
                    continue
                # The access helpers tolerate malformed attributes in other contexts.
                # Here an ambiguous policy cannot establish a shared-library match.
                attributes = metadata.get("attributes", {})
                if not isinstance(attributes, dict) or "mail_case_attachment" in attributes:
                    raise ValueError("invalid document visibility metadata")
                if CHAT_ATTRIBUTE in attributes:
                    policy = attributes[CHAT_ATTRIBUTE]
                    if not isinstance(policy, dict) or policy.get("visibility") not in (
                        PRIVATE_VISIBILITY, "documents",
                    ):
                        raise ValueError("invalid chat visibility metadata")
                digest = metadata.get("sha256")
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    raise ValueError("invalid document hash")
                if (
                    metadata.get("last_path") != indexed_path
                    or digest != indexed_digest
                    or type(indexed_size) is not int or indexed_size < 0
                    or ("size" in metadata and (
                        type(metadata["size"]) is not int or metadata["size"] != indexed_size
                    ))
                ):
                    raise ValueError("inconsistent document scan entry")
                known.add((digest, indexed_size))
            if monotonic() >= deadline:
                raise TimeoutError("folder preview scan deadline exceeded")
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning("Folder preview index unavailable (%s)", type(exc).__name__)
        return set(), True
    return known, False

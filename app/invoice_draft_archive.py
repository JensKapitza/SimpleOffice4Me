"""Atomic, read-only tombstones for never-issued invoice drafts.

The canonical file is replaced once. The envelope deliberately has no top-level
invoice_id: ordinary invoice readers cannot mistake archived values for a debt.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any

from .contact_store import ContactStore
from .document_store import CONTROL_DIR, DocumentStore, atomic_json_write, utc_now
from .file_lock import exclusive_file_lock

ARCHIVE_KIND = "simpleoffice-discarded-invoice-draft-v1"
_DRAFT_NUMBER = re.compile(r"DRAFT-\d{4}-\d{4,}")
logger = logging.getLogger(__name__)


def draft_revision(row: dict) -> str:
    """Bind confirmation to the entire draft, including same-clock edits."""
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _unissued(row: dict) -> bool:
    history = row.get("history")
    lines = row.get("lines")
    zugferd = row.get("zugferd") or {}
    return (
        row.get("status") == "draft"
        and isinstance(row.get("invoice_number"), str)
        and bool(_DRAFT_NUMBER.fullmatch(row["invoice_number"]))
        and isinstance(row.get("updated_at"), str) and bool(row["updated_at"])
        and isinstance(history, list) and all(isinstance(item, dict) for item in history)
        and not any(item.get("type") not in {"draft_created", "draft_updated",
                                            "draft_review_prepare", "draft_review_reopen"} for item in history)
        and isinstance(lines, list) and bool(lines) and all(isinstance(item, dict) for item in lines)
        and not any(row.get(key) for key in ("document_id", "payments", "credit_notes", "write_offs",
                                             "einvoice_snapshot", "einvoice_release", "finalization_error",
                                             "finalization_timings_ms", "credit_applied"))
        and isinstance(zugferd, dict) and zugferd.get("status", "not_created") == "not_created"
    )


def has_publication_artifact(path: Path) -> bool:
    """A failed or interrupted finalization is not an ordinary draft."""
    return any(item.name not in {path.name, path.with_suffix(".lock").name}
               for item in path.parent.glob(path.stem + ".*"))


def archived_draft(row: dict, invoice_id: str) -> dict | None:
    """Recognize only a complete internally consistent archive envelope."""
    if row.get("archive_kind") != ARCHIVE_KIND:
        return None
    original = row.get("original")
    receipt = row.get("receipt")
    if (set(row) != {"archive_kind", "original", "receipt"} or not isinstance(original, dict)
            or original.get("invoice_id") != invoice_id or not isinstance(original.get("contact_id"), str)
            or not original["contact_id"] or not _unissued(original) or not isinstance(receipt, dict)
            or receipt.get("revision") != draft_revision(original)
            or not all(isinstance(receipt.get(key), str) and receipt[key] for key in ("at", "actor"))):
        raise ValueError("invalid discarded invoice draft archive")
    return row


def read_archived_draft(root: Path, invoice_id: str) -> dict | None:
    from .business_document_generation import _invoice_store_path

    path = _invoice_store_path(root, invoice_id)
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(row, dict):
        raise ValueError("invalid invoice record")
    archived = archived_draft(row, invoice_id)
    if archived is not None and has_publication_artifact(path):
        raise ValueError("discarded draft has unexpected publication artifacts")
    return archived


def _finance_discard_guard(root: Path, row: dict):
    """No predecessor or finalization attempt may be stranded by discarding."""
    if not (root / CONTROL_DIR / "v3-finance.sqlite3").exists():
        return None
    from .v3_finance import FinanceLifecycleStore

    store = FinanceLifecycleStore(root)
    invoice_id = row["invoice_id"]
    lifecycle = store.by_external("invoice", invoice_id)
    if store.latest_attempt(invoice_id) is not None or (
        lifecycle is not None and (lifecycle.status not in {"draft", "cancelled"} or lifecycle.predecessor_id
                                   or lifecycle.document_id or lifecycle.number not in {"", row["invoice_number"]})
    ):
        raise ValueError("invoice lifecycle has a predecessor or finalization history")
    return store if lifecycle is not None else None


def discard_invoice_draft(root: Path, invoice_id: str, actor: str, revision: str) -> tuple[dict, bool]:
    """Archive a draft under the same reservation locks as save/finalization.

    The canonical envelope is authoritative; secondary audit and V3 projection
    failures cannot turn the archived record into an active invoice.
    """
    from .business_document_generation import _invoice_store_path, invoice

    path = _invoice_store_path(root, invoice_id)
    with exclusive_file_lock(path.with_suffix(".lock")), exclusive_file_lock(root / CONTROL_DIR / ".project-billing.lock"):
        row = invoice(root, invoice_id)
        if not ContactStore(root).can_manage(row["contact_id"], actor):
            raise PermissionError("contact access denied")
        if not re.fullmatch(r"[a-f0-9]{64}", revision) or not hmac.compare_digest(revision, draft_revision(row)):
            raise ValueError("invoice draft was changed; reload before discarding")
        if not _unissued(row) or has_publication_artifact(path):
            raise ValueError("only a never-finalized ordinary draft can be discarded")
        # A document link is independent evidence even if the draft JSON is stale.
        # Inspect existence without request ACL filtering; never return hidden metadata.
        if any((item.get("attributes") or {}).get("invoice_id") == invoice_id
               for item in super(DocumentStore, DocumentStore(root))._all_documents()):
            raise ValueError("an invoice document already exists")
        finance = _finance_discard_guard(root, row)
        archive = {"archive_kind": ARCHIVE_KIND, "original": row,
                   "receipt": {"at": utc_now(), "actor": actor, "revision": revision}}
        atomic_json_write(path, archive)
        sync_ok = True
        if finance is not None:
            try:
                finance.sync_invoice(row, actor)
            except (OSError, sqlite3.Error, ValueError, LookupError) as exc:
                logger.warning("Discarded draft finance projection not updated (%s)", type(exc).__name__)
                sync_ok = False
        try:
            DocumentStore(root).history.record("invoice_draft_discarded", actor, "invoice", invoice_id,
                {"invoice_number": row["invoice_number"], "contact_id": row["contact_id"], **archive["receipt"]})
        except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
            logger.warning("Discarded draft audit mirror not updated (%s)", type(exc).__name__)
            sync_ok = False
        return archive, sync_ok


def discarded_drafts(root: Path, actor: str) -> list[dict[str, Any]]:
    """Only contact managers may see archived draft summaries."""
    contacts = ContactStore(root)
    directory = root / CONTROL_DIR / "invoices"
    result = []
    for path in directory.glob("*.json"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", path.stem):
            continue
        envelope = read_archived_draft(root, path.stem)
        if envelope and contacts.can_manage(envelope["original"]["contact_id"], actor):
            row = envelope["original"]
            result.append({"invoice_id": row["invoice_id"], "invoice_number": row["invoice_number"],
                           "buyer": row.get("buyer", {}).get("name", ""), "receipt": envelope["receipt"]})
    return sorted(result, key=lambda row: row["receipt"]["at"], reverse=True)

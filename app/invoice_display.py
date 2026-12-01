"""Display-only fallbacks for invoice rendering (legacy rows)."""

from __future__ import annotations

import re

_CANONICAL_LOT_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _display_zugferd(value):
    """Display-only ZUGFeRD fallback for legacy invoice rows.

    Old persisted records may omit ``zugferd`` entirely or carry a
    malformed value, while the detail template strictly requires the
    mapping. This builds a safe copy for rendering only: present values
    are kept, missing ones fall back to ``not_recorded``/empty display
    data (the template's vocabulary for "never captured"). The stored
    JSON is never touched, and unrelated template errors still
    surface unchanged.
    """
    source = value if isinstance(value, dict) else {}
    validation = source.get("validation")
    if not isinstance(validation, dict):
        validation = {}
    fallback = dict(source)
    fallback["status"] = source.get("status") or "not_recorded"
    fallback["version"] = source.get("version") or ""
    fallback["profile"] = source.get("profile") or ""
    fallback["pdfa_pipeline"] = source.get("pdfa_pipeline") or ""
    fallback["validation"] = validation
    return fallback


def _display_invoice(root, row, payment_state, *, include_lot_positions=False):
    display = {**row, "payment_state": payment_state, "zugferd": _display_zugferd(row.get("zugferd"))}
    display["lot_positions"] = _frozen_lot_positions(root, row) if include_lot_positions else {}
    return display


def _frozen_lot_positions(root, row):
    """Match exact frozen position IDs and object IDs, never free text or sequence numbers."""
    from .einvoice_snapshot import read_snapshot, snapshot_digest
    from .library.lot_movements import LotMovementLog
    from .library.store import LibraryStore

    meta = row.get("einvoice_snapshot")
    if row.get("status") not in {"open", "partial", "paid", "overdue", "credited", "written_off"}:
        return {}
    if not row.get("document_id") or not isinstance(meta, dict) or not meta.get("sha256"):
        return {}

    def identities(lines):
        if not isinstance(lines, list):
            raise ValueError("invalid invoice lines")
        result = {}
        for line in lines:
            if not isinstance(line, dict) or type(line.get("line_id")) not in (int, str):
                raise ValueError("invalid invoice line")
            position = str(line["line_id"])
            if not position or position in result:
                raise ValueError("ambiguous invoice positions")
            result[position] = line.get("object_id") or ""
        return result

    try:
        frozen = read_snapshot(root, row["invoice_id"])
        if (snapshot_digest(frozen) != meta["sha256"]
                or any(frozen.get(key) != row.get(key) for key in ("invoice_id", "contact_id", "invoice_number"))):
            return {}
        positions = identities(frozen.get("lines"))
        current = identities(row.get("lines"))
        matches = {key: lot for key, lot in positions.items()
                   if isinstance(lot, str) and _CANONICAL_LOT_UUID.fullmatch(lot) and current.get(key) == lot}
        registered = LotMovementLog(LibraryStore(root)).registered_lots(matches.values()) if matches else set()
    except (KeyError, OSError, TypeError, ValueError):
        return {}
    return {key: lot for key, lot in matches.items() if lot in registered}

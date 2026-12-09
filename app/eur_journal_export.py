"""Read-only supplement for confirmed, owner-scoped journal allocations."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .document_store_core import CONTROL_DIR
from .eur_period_exports import MAX_RECEIPTS, write_receipt_original
from .eur_store import EurReceiptStore
from .euer_store import EuerStore
from .finance_store import FinanceStore
from .safe_paths import safe_filename
from .v2.contracts import LogicalObjectId
from .v2.storage_runtime import storage_for

MAX_JOURNAL_ALLOCATIONS = 4000


def journal_review(root: Path, actor: str, period, collected_rows: list[dict]) -> dict:
    report = {"items": [], "excluded": {}}
    if not (root / CONTROL_DIR / "finance.sqlite3").is_file():
        return report
    if period.basis != "booking":
        raise ValueError("journal review requires bank booking dates")
    start, end = period.date_range()
    allocations = FinanceStore(root).journal_receipt_matches(actor, start, end)
    if len(allocations) > MAX_JOURNAL_ALLOCATIONS:
        raise ValueError("too many journal allocations")
    by_booking: dict[str, list[dict]] = {}
    for match in allocations:
        by_booking.setdefault(match["source_id"], []).append(match)
    if len(by_booking) > MAX_RECEIPTS:
        raise ValueError("too many journal bookings")
    bookings = {booking["booking_id"]: booking for booking in EuerStore(root).bookings(actor=actor)}
    occurrences = Counter(row.get("document_id") for row in bookings.values() if row.get("document_id"))
    already_collected: dict[str, list[str]] = {}
    for receipt in collected_rows:
        for original in (receipt, receipt.get("alternate_document") or {}):
            if original.get("document_id"):
                already_collected.setdefault(original["document_id"], []).append(original.get("document_sha256", ""))
    storage = storage_for(root, actor)
    excluded: Counter[str] = Counter()
    for booking_id, matches in by_booking.items():
        row = bookings.get(booking_id)
        if not row:
            excluded["not_posted"] += 1
            continue
        document_id = row.get("document_id")
        if not document_id:
            excluded["no_document"] += 1
            continue
        if occurrences[document_id] != 1:
            excluded["ambiguous"] += 1
            continue
        try:
            gross = Decimal(row["gross"]) * 100
            direction = row["direction"]
            currency = row["currency"]
            if not (gross.is_finite() and gross > 0 and currency == "EUR" and direction in {"expense", "income"}
                    and 0 < sum(match["allocated_cents"] for match in matches) <= gross and all(
                        match["currency"] == currency and match["allocated_cents"] > 0
                        and (match["amount_cents"] < 0 if direction == "expense" else match["amount_cents"] > 0)
                        for match in matches)):
                raise ValueError("unresolved allocation")
        except (KeyError, TypeError, ValueError, InvalidOperation):
            excluded["allocation_conflict"] += 1
            continue
        stored = storage.stat(LogicalObjectId(document_id))
        if not stored.ok or not re.fullmatch(r"[a-f0-9]{64}", stored.value.version):
            excluded["unavailable"] += 1
            continue
        regular_versions = already_collected.get(document_id, [])
        if regular_versions and regular_versions != [stored.value.version]:
            excluded["regular_conflict"] += 1
            continue
        report["items"].append({
            "reuse_regular": bool(regular_versions),
            "booking_id": booking_id,
            "document_id": document_id,
            "document_name": safe_filename(Path(stored.value.location.relative_path).name, fallback="Journalbeleg"),
            "document_sha256": stored.value.version,
            "description": row.get("description", ""),
            "document_date": row.get("document_date", ""),
            "matches": matches,
        })
    report["excluded"] = dict(excluded)
    return report


def preview_digest(rows, matches, review) -> str:
    canonical = json.dumps([rows, matches, review], ensure_ascii=True, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def append_journal(archive, storage, items, remaining: int, regular_files: dict) -> None:
    if not items:
        return
    original_index, match_index = io.StringIO(newline=""), io.StringIO(newline="")
    files = csv.writer(original_index, delimiter=";")
    alloc = csv.writer(match_index, delimiter=";")
    files.writerow(["Journalbuchung-ID", "Datei im ZIP", "SHA-256"])
    alloc.writerow(["Journalbuchung-ID", "Bankbuchungsdatum", "Zuordnung EUR", "Bankumsatz-ID", "Zuordnung-ID"])
    safe = EurReceiptStore._csv_safe_text
    for index, row in enumerate(items, start=1):
        if row["reuse_regular"]:
            name, digest = regular_files.get(row["document_id"], ("", ""))
            if digest != row["document_sha256"]:
                raise ValueError("regular receipt version changed")
        else:
            name = f"Journalbelege/{index:04d}_{row['document_name']}"
            with archive.open(name, "w") as member:
                remaining -= write_receipt_original(storage, row, member, remaining)
        files.writerow([safe(row["booking_id"]), safe(name), row["document_sha256"]])
        for match in row["matches"]:
            cents = match["allocated_cents"]
            alloc.writerow([safe(row["booking_id"]), match["booking_date"],
                            f"{cents // 100}.{cents % 100:02d}", safe(match["transaction_id"]), safe(match["match_id"])])
    archive.writestr("Journal-Belegdateien.csv", ("﻿" + original_index.getvalue()).encode("utf-8"))
    archive.writestr("Journal-Kontoabgleich.csv", ("﻿" + match_index.getvalue()).encode("utf-8"))
    archive.writestr("Journal-Hinweise.txt", (
        "Journalbelege sind die bei der Vorschau aktuell gespeicherten Dateiversionen. "
        "Ein historischer Originalstand zum Buchungszeitpunkt wird nicht behauptet.\n"
        "Die Journal-Kontozuordnungen wurden weder kopiert noch neu gebucht.\n"
    ).encode("utf-8"))

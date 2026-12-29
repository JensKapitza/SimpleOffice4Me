"""Inert persistence contract for explicitly confirmed, non-monetary scan evidence.

Only the trusted server-side review receipt may construct a selection. The
web caller binds it to the authenticated session, exact selected row and
transaction, and CSRF. This module registers no routes or worker.
"""
from dataclasses import dataclass
from datetime import date
import hashlib
import json
import math
import re
import time
from typing import Callable

from .finance_scan_archived_source import ScanSource
from .finance_scan_batch_preview import BatchCheck
from .finance_scan_rows import StatementRowDraft
from .finance_schema import iban_checksum_valid, new_id
from .finance_store import FinanceStore

_MAX_PAGE_LINKS = 1000
MAX_BOOKINGS_PER_DAY = 100
_READ_LIMIT = 4
_MAX_ROWS = 30_000
_DIGEST = re.compile(r"[0-9a-f]{64}", re.ASCII)
_ID = re.compile(r"[A-Za-z0-9_-]{1,128}", re.ASCII)
_OWNER = re.compile(r"user:[1-9][0-9]{0,18}", re.ASCII)
_SCHEMA = """CREATE TABLE IF NOT EXISTS finance_scan_evidence_link (
    evidence_id TEXT PRIMARY KEY, owner_key TEXT NOT NULL, owner TEXT NOT NULL,
    account_id TEXT NOT NULL, transaction_id TEXT NOT NULL,
    document_id TEXT NOT NULL, revision_sha256 TEXT NOT NULL, physical_page INTEGER NOT NULL,
    profile_version INTEGER NOT NULL, profile_digest TEXT NOT NULL, page_digest TEXT NOT NULL,
    row_digest TEXT NOT NULL, row_numbers TEXT NOT NULL, created_at INTEGER NOT NULL,
    account_digest TEXT NOT NULL DEFAULT '', transaction_digest TEXT NOT NULL DEFAULT '',
    UNIQUE(owner_key,document_id,revision_sha256,physical_page,row_digest),
    UNIQUE(owner_key,document_id,revision_sha256,transaction_id),
    FOREIGN KEY(account_id) REFERENCES finance_account(account_id),
    FOREIGN KEY(transaction_id) REFERENCES finance_bank_transaction(transaction_id)
)"""


def _ensure_schema(db):
    db.execute(_SCHEMA)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(finance_scan_evidence_link)")}
    # A conditional predecessor may already have local links. Never infer an
    # old booking snapshot from its current values merely to expose it.
    if "account_digest" not in columns:
        db.execute("ALTER TABLE finance_scan_evidence_link ADD COLUMN account_digest TEXT NOT NULL DEFAULT ''")
    if "transaction_digest" not in columns:
        db.execute("ALTER TABLE finance_scan_evidence_link ADD COLUMN transaction_digest TEXT NOT NULL DEFAULT ''")
    db.execute("CREATE INDEX IF NOT EXISTS finance_scan_evidence_owner_tx_idx ON finance_scan_evidence_link(owner_key,owner,transaction_id)")


def _hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def matching_day_candidates(items, row):
    """Same bounded canonical day and matching candidate set at review/commit."""
    if len(items) > MAX_BOOKINGS_PER_DAY:
        return None
    return tuple(tx for tx in items if tx["amount_cents"] == row.amount_cents and tx["currency"] == row.currency)


def candidate_set_digest(candidates):
    if candidates is None:
        return None
    return _hash(tuple(sorted(candidates, key=lambda item: item["transaction_id"])))


def _row_signature(row: StatementRowDraft, source: ScanSource) -> tuple[str, tuple[int, ...]]:
    numbers = tuple(item.row_number for item in row.evidence)
    if (not numbers or len(numbers) > 128 or numbers != tuple(sorted(set(numbers)))
            or any(type(number) is not int or not 1 <= number <= _MAX_ROWS for number in numbers)):
        raise ValueError("invalid scan row evidence")
    evidence = []
    for item in row.evidence:
        box = item.bounds
        if (item.page != source.physical_page or item.source not in {"pdf_text", "local_ocr"}
                or len(box) != 4 or any(type(value) not in {float, int} or not math.isfinite(value)
                                        or not 0 <= value <= 1 for value in box)
                or not box[0] < box[2] or not box[1] < box[3]
                or not isinstance(item.raw_text, str) or len(item.raw_text) > 4 * 1024 * 1024):
            raise ValueError("invalid scan row evidence")
        evidence.append((item.source, item.page, item.row_number, tuple(float(v).hex() for v in box), item.raw_text))
    # Text and OCR values influence identity but are never persisted or logged.
    return _hash((evidence, row.cells, row.booking_date, row.amount_cents, row.warnings)), numbers


@dataclass(frozen=True)
class ReviewedScanRow:
    account_id: str
    currency: str
    source: ScanSource
    profile_version: int
    profile_digest: str
    page_digest: str
    row_digest: str
    row_numbers: tuple[int, ...]
    booking_date: str
    amount_cents: int


def reviewed_scan_row(result: BatchCheck, source: ScanSource, row_index: int, *,
                      profile_version: int, profile_digest: str) -> ReviewedScanRow:
    """Bind a specific recognized row, not a reconstruction from form text."""
    if (result.scan.page_status != "complete" or result.scan.missing_pages
            or result.scan.balance_status == "mismatch"
            or type(profile_version) is not int or profile_version < 1
            or not isinstance(profile_digest, str) or not _DIGEST.fullmatch(profile_digest)):
        raise ValueError("scan review unavailable")
    matches = [page for page in result.pages if page.source == source]
    if len(matches) != 1:
        raise ValueError("scan review unavailable")
    page = matches[0]
    key = page.scan.statement_key
    if (not key or len(key) != 4 or not _ID.fullmatch(key[0]) or not re.fullmatch(r"[A-Z]{3}", key[3])
            or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", key[2])
            or type(row_index) is not int or not 0 <= row_index < len(page.rows) <= _MAX_ROWS):
        raise ValueError("scan review unavailable")
    row = page.rows[row_index]
    if (row.warnings or not row.booking_date or type(row.amount_cents) is not int
            or not 0 < abs(row.amount_cents) <= 99_999_999_999
            or date.fromisoformat(row.booking_date).isoformat() != row.booking_date
            or row.booking_date[:7] != key[2]):
        raise ValueError("scan row not comparable")
    signatures = [_row_signature(item, source) for item in page.rows]
    all_numbers = [number for _, numbers in signatures for number in numbers]
    if len(all_numbers) != len(set(all_numbers)):
        raise ValueError("ambiguous physical scan rows")
    row_digest, row_numbers = signatures[row_index]
    page_digest = _hash((key, profile_version, profile_digest, signatures))
    return ReviewedScanRow(key[0], key[3], source, profile_version, profile_digest, page_digest,
                           row_digest, row_numbers, row.booking_date, row.amount_cents)


@dataclass(frozen=True)
class ReviewedSelection:
    owner_key: str  # stable authenticated user:<id>, not a submitted value
    actor: str      # canonical FinanceStore actor for the existing account
    transaction_id: str
    row: ReviewedScanRow
    # Only independently confirmed counterparty data, never inferred OCR IBAN.
    confirmed_counterparty_iban: str = ""


@dataclass(frozen=True)
class EvidenceLink:
    evidence_id: str
    transaction_id: str
    source: ScanSource
    row_numbers: tuple[int, ...]


def _owner_valid(owner_key, actor) -> bool:
    return (isinstance(owner_key, str) and _OWNER.fullmatch(owner_key) is not None
            and int(owner_key[5:]) <= (1 << 63) - 1 and isinstance(actor, str)
            and bool(actor.strip()) and len(actor) <= 120 and actor == " ".join(actor.strip().split()))


def _allowed(check, *args) -> bool:
    try:
        return check is not None and check(*args) is True
    except Exception:
        return False


def _link(row) -> EvidenceLink:
    return EvidenceLink(row["evidence_id"], row["transaction_id"],
                        ScanSource(row["document_id"], row["revision_sha256"], row["physical_page"]),
                        tuple(json.loads(row["row_numbers"])))


@dataclass(frozen=True)
class BookingEvidenceRead:
    account_digest: str
    transaction_digest: str
    links: tuple[EvidenceLink, ...]
    unavailable: bool = False
    more: bool = False


class ScanEvidenceLinks:
    """Use canonical finance.sqlite3; never insert/update a financial row."""
    def __init__(self, finance: FinanceStore):
        self.finance = finance

    def confirm(self, selection: ReviewedSelection, *, confirmed: bool = False,
                current: Callable[[ReviewedSelection], bool] | None = None,
                expected_digests: tuple[str, str] | None = None,
                expected_candidates: str | None = None,
                batch_sources: tuple[ScanSource, ...] = ()) -> EvidenceLink:
        """Caller has validated CSRF and consumed/bound an opaque review receipt.

        Callback must recheck current authenticated identity, document source
        revision and profile, and exact immutable row against the fresh review.
        A failure or absent callback is denied. Receipt-driven callers also
        provide exact account and booking row digests, verified under the same
        transaction as the insert.
        Cross-storage atomicity is not promised: every later read revalidates.
        """
        row, actor, owner = selection.row, selection.actor, selection.owner_key
        if (confirmed is not True or not _owner_valid(owner, actor)
                or not isinstance(selection.transaction_id, str) or not _ID.fullmatch(selection.transaction_id)
                or not _allowed(current, selection)):
            raise PermissionError("scan evidence unavailable")
        if expected_digests is not None and (type(expected_digests) is not tuple
                or len(expected_digests) != 2 or any(not isinstance(value, str) or not _DIGEST.fullmatch(value)
                                                      for value in expected_digests)):
            raise PermissionError("scan evidence unavailable")
        if (expected_candidates is not None and
                (not isinstance(expected_candidates, str) or not _DIGEST.fullmatch(expected_candidates)
                 or type(batch_sources) is not tuple or not 2 <= len(batch_sources) <= 4
                 or any(not isinstance(item, ScanSource) for item in batch_sources) or row.source not in batch_sources
                 or len({item.document_id for item in batch_sources}) != len(batch_sources)
                 or any(item.physical_page != 1 for item in batch_sources))):
            raise PermissionError("scan evidence unavailable")
        if expected_candidates is None and batch_sources:
            raise PermissionError("scan evidence unavailable")
        iban = selection.confirmed_counterparty_iban
        if iban and not iban_checksum_valid(iban):
            raise ValueError("counterparty not confirmed")
        source = row.source
        with self.finance._db() as db:
            if expected_digests is not None:
                db.execute("PRAGMA busy_timeout=1000")
            db.execute("BEGIN IMMEDIATE")
            tx = db.execute("""SELECT t.*, a.iban AS account_iban FROM finance_bank_transaction t
                JOIN finance_account a ON a.account_id=t.account_id
                WHERE t.transaction_id=? AND t.account_id=? AND a.owner=? AND a.active=1
                  AND a.kind='bank' AND a.currency=? AND t.currency=?""",
                            (selection.transaction_id, row.account_id, actor, row.currency, row.currency)).fetchone()
            if (not tx or tx["booking_date"] != row.booking_date or tx["amount_cents"] != row.amount_cents
                    or (iban and (tx["counterparty_iban"] != iban or tx["account_iban"] == iban))):
                raise ValueError("scan selection no longer matches an authorized booking")
            account_snapshot = db.execute("SELECT * FROM finance_account WHERE account_id=?", (row.account_id,)).fetchone()
            tx_snapshot = db.execute("SELECT * FROM finance_bank_transaction WHERE transaction_id=?",
                                     (selection.transaction_id,)).fetchone()
            if account_snapshot is None or tx_snapshot is None:
                raise PermissionError("scan evidence unavailable")
            snapshot_digests = (_hash(dict(account_snapshot)), _hash(dict(tx_snapshot)))
            if expected_digests is not None and snapshot_digests != expected_digests:
                raise PermissionError("scan evidence unavailable")
            if expected_candidates is not None:
                day = db.execute("""SELECT * FROM finance_bank_transaction
                    WHERE account_id=? AND booking_date=? ORDER BY booking_date DESC,created_at DESC,transaction_id DESC LIMIT ?""",
                    (row.account_id, row.booking_date, MAX_BOOKINGS_PER_DAY + 1)).fetchall()
                if candidate_set_digest(matching_day_candidates([dict(item) for item in day], row)) != expected_candidates:
                    raise PermissionError("scan evidence unavailable")
            _ensure_schema(db)
            if batch_sources:
                for other in batch_sources:
                    if other != source and db.execute("""SELECT 1 FROM finance_scan_evidence_link
                        WHERE owner_key=? AND document_id=? AND revision_sha256=? AND physical_page=? AND transaction_id=?""",
                        (owner, other.document_id, other.revision_sha256, other.physical_page,
                         selection.transaction_id)).fetchone():
                        raise ValueError("booking already associated with this statement selection")
            page = db.execute("""SELECT * FROM finance_scan_evidence_link
                WHERE owner_key=? AND document_id=? AND revision_sha256=? AND physical_page=? LIMIT ?""",
                (owner, source.document_id, source.revision_sha256, source.physical_page, _MAX_PAGE_LINKS + 1)).fetchall()
            if len(page) > _MAX_PAGE_LINKS:
                raise ValueError("scan association limit reached")
            for previous in page:
                if previous["account_id"] != row.account_id or previous["page_digest"] != row.page_digest:
                    raise ValueError("scan layout or account changed; review required")
                if set(json.loads(previous["row_numbers"])) & set(row.row_numbers):
                    if (previous["transaction_id"] == selection.transaction_id and previous["row_digest"] == row.row_digest
                            and previous["owner"] == actor and _allowed(current, selection)):
                        old_digests = previous["account_digest"], previous["transaction_digest"]
                        if old_digests == snapshot_digests:
                            return _link(previous)
                        # Only a new explicit receipt review can attach missing
                        # predecessor snapshots. Never backfill during a GET or
                        # overwrite a different, previously confirmed snapshot.
                        if old_digests == ("", "") and expected_digests == snapshot_digests:
                            db.execute("""UPDATE finance_scan_evidence_link SET account_digest=?,transaction_digest=?
                                WHERE evidence_id=? AND account_digest='' AND transaction_digest=''""",
                                (*snapshot_digests, previous["evidence_id"]))
                            self.finance._audit(db, actor, "scan_evidence_reconfirmed", "scan_evidence", previous["evidence_id"])
                            if not _allowed(current, selection):
                                raise PermissionError("scan evidence unavailable")
                            return _link(previous)
                    raise ValueError("scan row already associated")
            if len(page) >= _MAX_PAGE_LINKS or db.execute("""SELECT 1 FROM finance_scan_evidence_link
                    WHERE owner_key=? AND document_id=? AND revision_sha256=? AND transaction_id=?""",
                    (owner, source.document_id, source.revision_sha256, selection.transaction_id)).fetchone():
                raise ValueError("booking already associated with this original or limit reached")
            evidence_id = new_id("scan-evidence")
            db.execute("""INSERT INTO finance_scan_evidence_link
                (evidence_id,owner_key,owner,account_id,transaction_id,document_id,revision_sha256,physical_page,
                 profile_version,profile_digest,page_digest,row_digest,row_numbers,created_at,account_digest,transaction_digest)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (evidence_id, owner, actor, row.account_id, selection.transaction_id, source.document_id,
                 source.revision_sha256, source.physical_page, row.profile_version, row.profile_digest,
                 row.page_digest, row.row_digest, json.dumps(row.row_numbers), int(time.time()), *snapshot_digests))
            self.finance._audit(db, actor, "scan_evidence_confirmed", "scan_evidence", evidence_id)
            if not _allowed(current, selection):
                raise PermissionError("scan evidence unavailable")
            return EvidenceLink(evidence_id, selection.transaction_id, source, row.row_numbers)

    def get(self, owner_key: str, actor: str, transaction_id: str, evidence_id: str, *,
            source_current: Callable[[str, str, ScanSource], bool] | None = None) -> EvidenceLink | None:
        """Resolve only an exact owner/link/booking binding with current source rights."""
        if (not _owner_valid(owner_key, actor) or not isinstance(transaction_id, str) or not _ID.fullmatch(transaction_id)
                or not isinstance(evidence_id, str) or not _ID.fullmatch(evidence_id)):
            return None
        with self.finance._db() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='finance_scan_evidence_link'").fetchone():
                return None
            row = db.execute("""SELECT e.* FROM finance_scan_evidence_link e
                JOIN finance_bank_transaction t ON t.transaction_id=e.transaction_id AND t.account_id=e.account_id
                JOIN finance_account a ON a.account_id=e.account_id
                WHERE e.owner_key=? AND e.owner=? AND e.transaction_id=? AND e.evidence_id=?
                  AND a.owner=? AND a.active=1 AND a.kind='bank'""",
                (owner_key, actor, transaction_id, evidence_id, actor)).fetchone()
            if not row:
                return None
            result = _link(row)
            return result if _allowed(source_current, owner_key, actor, result.source) else None


    def read_booking(self, owner_key: str, actor: str, transaction_id: str, *,
                     evidence_id: str = "") -> BookingEvidenceRead | None:
        """Owner-scoped bounded snapshot of stored links, never creates a table.

        A legacy or changed booking/account digest is represented only by a
        neutral unavailable marker. The HTTP caller must still check document
        rights and verify source bytes before exposing any link or row data.
        """
        if (not _owner_valid(owner_key, actor) or not isinstance(transaction_id, str) or not _ID.fullmatch(transaction_id)
                or not isinstance(evidence_id, str) or (evidence_id and not _ID.fullmatch(evidence_id))):
            return None
        with self.finance._db() as db:
            db.execute("BEGIN")
            tx = db.execute("""SELECT t.* FROM finance_bank_transaction t
                JOIN finance_account a ON a.account_id=t.account_id
                WHERE t.transaction_id=? AND a.owner=? AND a.active=1 AND a.kind='bank' AND a.currency=t.currency""",
                            (transaction_id, actor)).fetchone()
            if tx is None:
                return None
            account = db.execute("SELECT * FROM finance_account WHERE account_id=?", (tx["account_id"],)).fetchone()
            account_digest, tx_digest = _hash(dict(account)), _hash(dict(tx))
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='finance_scan_evidence_link'").fetchone():
                return BookingEvidenceRead(account_digest, tx_digest, ())
            records = db.execute("""SELECT * FROM finance_scan_evidence_link
                WHERE owner_key=? AND owner=? AND transaction_id=?
                  AND (?='' OR evidence_id=?) ORDER BY evidence_id LIMIT ?""",
                (owner_key, actor, transaction_id, evidence_id, evidence_id, _READ_LIMIT + 1)).fetchall()
            links = []
            unavailable = False
            for record in records[:_READ_LIMIT]:
                try:
                    if (record["account_id"] != tx["account_id"]
                            or (record["account_digest"], record["transaction_digest"]) != (account_digest, tx_digest)):
                        raise ValueError("stale evidence")
                    link = _link(record)
                    if (not _ID.fullmatch(link.evidence_id) or link.source.physical_page != 1
                            or not link.row_numbers or len(link.row_numbers) > 128
                            or any(type(n) is not int or not 1 <= n <= _MAX_ROWS for n in link.row_numbers)
                            or tuple(sorted(set(link.row_numbers))) != link.row_numbers):
                        raise ValueError("invalid evidence")
                except (ValueError, KeyError, IndexError, TypeError):
                    unavailable = True
                    continue
                links.append(link)
            return BookingEvidenceRead(account_digest, tx_digest, tuple(links), unavailable, len(records) > _READ_LIMIT)

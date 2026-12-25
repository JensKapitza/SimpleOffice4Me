"""Durable finance core shared by banking, invoices, rentals and EÜR.

Existing feature stores remain canonical until explicit adapters migrate them.
Raw bank transactions are append-only; categorisation and matching reference the
raw records instead of rewriting imported bank data.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
from datetime import date
from .sqlite_utils import connect as sqlite_connect
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Iterator

from .document_store import CONTROL_DIR
from .finance_schema import (
    ACCOUNT_KINDS, ALLOCATION_TARGETS, ENTRY_DIRECTIONS, ENTRY_STATUSES, SCHEMA,
    SOURCE_TYPES, TAG_RE, OBLIGATION_KINDS, RECURRENCE_UNITS, TAX_YEAR_STATUSES, BANK_CONNECTION_STATUSES, currency, iso_date, new_id, normalize_iban,
    incoming_duplicate_sender, positive_cents, signed_cents, text, transaction_fingerprint,
)


def _now() -> int:
    return int(time.time())


class LegacyStatementAmbiguous(ValueError):
    """The original file has a legacy batch with no reliable section identity."""


BANK_BOOKING_PAGE_SIZE = 100
FINTS_CHALLENGE_TTL_SECONDS = 5 * 60
MAX_ACTIVE_FINTS_CHALLENGES_PER_USER = 3
MAX_ACTIVE_FINTS_CHALLENGES = 100
MAX_FINTS_CHALLENGE_PAYLOAD_BYTES = 512 * 1024
FINTS_CHALLENGE_PURPOSE = "finance_fints_challenge"
MAX_COMPLETED_FINTS_MAPPINGS = 100
_FINTS_CHALLENGE_FIELDS = {
    "version", "operation", "step", "client_data", "dialog_data", "challenge_data",
    "remote_account_id", "account_currency", "challenge_text", "decoupled",
}
_FINTS_TRANSACTION_CHALLENGE_FIELDS = _FINTS_CHALLENGE_FIELDS | {
    "start_date", "end_date", "local_account_id", "completed_mappings",
}
_SENSITIVE_CREDENTIAL_KEY_TOKENS = frozenset({
    "pin", "tan", "password", "passwd", "passcode", "secret", "secrets",
    "credential", "credentials", "pincode", "pinvalue", "pinnumber", "pinsecret",
    "pinhash", "tancode", "tanvalue", "tannumber", "tansecret", "tanhash",
    "passwordhash", "secretkey",
})


def _validated_fints_challenge_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("FinTS-SCA-Zustand hat ein ungültiges Format")
    operation = payload.get("operation")
    if type(payload.get("version")) is not int or payload["version"] != 1:
        raise ValueError("FinTS-SCA-Zustand hat eine ungültige Version")
    if not isinstance(operation, str) or operation not in {"balance", "transactions"}:
        raise ValueError("FinTS-SCA-Vorgang wird nicht unterstützt")
    allowed_steps = {"accounts", "balance"} if operation == "balance" else {"accounts", "transactions"}
    expected_fields = _FINTS_CHALLENGE_FIELDS if operation == "balance" else _FINTS_TRANSACTION_CHALLENGE_FIELDS
    if not isinstance(payload.get("step"), str) or payload["step"] not in allowed_steps:
        raise ValueError("FinTS-SCA-Schritt wird nicht unterstützt")
    if not isinstance(payload.get("decoupled"), bool):
        raise ValueError("FinTS-SCA-Methode ist ungültig")
    for key in ("client_data", "dialog_data", "challenge_data"):
        if not isinstance(payload.get(key), str) or not payload[key] or len(payload[key]) > MAX_FINTS_CHALLENGE_PAYLOAD_BYTES:
            raise ValueError("FinTS-SCA-Zustand enthält ungültige Dialogdaten")
    if not isinstance(payload.get("remote_account_id"), str) or not 1 <= len(payload["remote_account_id"]) <= 200:
        raise ValueError("FinTS-SCA-Kontozuordnung ist ungültig")
    if not isinstance(payload.get("account_currency"), str) or len(payload["account_currency"]) > 3:
        raise ValueError("FinTS-SCA-Währung ist ungültig")
    if not isinstance(payload.get("challenge_text"), str) or len(payload["challenge_text"]) > 2000:
        raise ValueError("FinTS-SCA-Anweisung ist ungültig")
    def contains_credential_key(value: Any) -> bool:
        if isinstance(value, dict):
            for key, nested in value.items():
                split_camel_case = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(key))
                key_tokens = set(re.findall(r"[a-z0-9]+", split_camel_case.casefold()))
                if key_tokens.intersection(_SENSITIVE_CREDENTIAL_KEY_TOKENS):
                    return True
                if contains_credential_key(nested):
                    return True
        elif isinstance(value, list):
            return any(contains_credential_key(item) for item in value)
        return False

    if contains_credential_key(payload):
        raise ValueError("PIN und TAN dürfen nicht im SCA-Zustand gespeichert werden")
    if set(payload) != expected_fields:
        raise ValueError("FinTS-SCA-Zustand hat ein ungültiges Format")
    if not all(isinstance(payload[key], str) for key in ("client_data", "dialog_data", "challenge_data")):
        raise ValueError("FinTS-SCA-Zustand enthält ungültige Dialogdaten")
    if any(not re.fullmatch(r"[A-Za-z0-9_+/=-]+", payload[key]) for key in ("client_data", "dialog_data", "challenge_data")):
        raise ValueError("FinTS-SCA-Zustand enthält ungültige Dialogdaten")
    if operation == "transactions":
        if not isinstance(payload.get("local_account_id"), str) or not 1 <= len(payload["local_account_id"]) <= 100:
            raise ValueError("FinTS-SCA-Kontozuordnung ist ungültig")
        try:
            start_date = date.fromisoformat(payload.get("start_date", ""))
            end_date = date.fromisoformat(payload.get("end_date", ""))
        except (TypeError, ValueError) as exc:
            raise ValueError("FinTS-SCA-Zeitraum ist ungültig") from exc
        if (start_date.isoformat() != payload["start_date"] or end_date.isoformat() != payload["end_date"]
                or end_date < start_date or (end_date - start_date).days > 370):
            raise ValueError("FinTS-SCA-Zeitraum ist ungültig")
        completed = payload.get("completed_mappings")
        if not isinstance(completed, list) or len(completed) > MAX_COMPLETED_FINTS_MAPPINGS:
            raise ValueError("FinTS-SCA-Fortschritt ist ungültig")
        completed_ids: set[str] = set()
        for mapping in completed:
            if (
                not isinstance(mapping, dict)
                or set(mapping) != {"remote_account_id", "account_id"}
                or not isinstance(mapping.get("remote_account_id"), str)
                or not 1 <= len(mapping["remote_account_id"]) <= 200
                or not isinstance(mapping.get("account_id"), str)
                or not 1 <= len(mapping["account_id"]) <= 100
                or mapping["remote_account_id"] in completed_ids
                or mapping["remote_account_id"] == payload["remote_account_id"]
            ):
                raise ValueError("FinTS-SCA-Fortschritt ist ungültig")
            completed_ids.add(mapping["remote_account_id"])
    return payload


def _fints_challenge_mapping_bindings_match(
    db: sqlite3.Connection, connection_id: str, payload: dict[str, Any],
) -> bool:
    current = db.execute(
        "SELECT account_id FROM finance_bank_connection_account "
        "WHERE connection_id=? AND remote_account_id=?",
        (connection_id, payload["remote_account_id"]),
    ).fetchone()
    if current is None:
        return False
    if payload["operation"] == "transactions":
        if str(current["account_id"]) != payload["local_account_id"]:
            return False
        for completed in payload["completed_mappings"]:
            row = db.execute(
                "SELECT account_id FROM finance_bank_connection_account "
                "WHERE connection_id=? AND remote_account_id=?",
                (connection_id, completed["remote_account_id"]),
            ).fetchone()
            if row is None or str(row["account_id"]) != completed["account_id"]:
                return False
    return True


class FinanceStore:
    """SQLite finance store with source idempotency and explicit allocation data."""

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.control = self.root / CONTROL_DIR
        self.path = self.control / "finance.sqlite3"
        self.initialize()

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        self.control.mkdir(parents=True, exist_ok=True)
        db = sqlite_connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def initialize(self) -> None:
        with self._db() as db:
            db.executescript(SCHEMA)
            # Serialize the index migration. Legacy rows remain explicitly
            # unknown (-1); there is no guessed rewrite of existing bookings.
            batch_columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(finance_import_batch)")}
            batch_indexes = {str(row["name"]) for row in db.execute("PRAGMA index_list(finance_import_batch)")}
            if ("statement_index" not in batch_columns or "finance_import_segment_uq" not in batch_indexes
                    or "finance_import_file_uq" in batch_indexes):
                db.execute("BEGIN IMMEDIATE")
                batch_columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(finance_import_batch)")}
                if "statement_index" not in batch_columns:
                    db.execute("ALTER TABLE finance_import_batch ADD COLUMN statement_index INTEGER NOT NULL DEFAULT -1 CHECK(statement_index >= -1)")
                db.execute("CREATE UNIQUE INDEX IF NOT EXISTS finance_import_segment_uq "
                           "ON finance_import_batch(account_id, file_sha256, statement_index) WHERE file_sha256 <> ''")
                db.execute("DROP INDEX IF EXISTS finance_import_file_uq")
            # Forward-only additive migration for databases created by an
            # earlier Finance Core draft. Never drop or rewrite finance data.
            columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(finance_bank_connection)").fetchall()}
            if columns and "bank_code" not in columns:
                db.execute("ALTER TABLE finance_bank_connection ADD COLUMN bank_code TEXT NOT NULL DEFAULT ''")
            match_columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(finance_transaction_match)").fetchall()}
            if match_columns and "allocated_cents" not in match_columns:
                db.execute("ALTER TABLE finance_transaction_match ADD COLUMN allocated_cents INTEGER NOT NULL DEFAULT 0")
            challenge_columns = {str(row["name"]) for row in db.execute("PRAGMA table_info(finance_fints_challenge)").fetchall()}
            if challenge_columns and "operation" not in challenge_columns:
                db.execute("ALTER TABLE finance_fints_challenge ADD COLUMN operation TEXT NOT NULL DEFAULT 'balance'")

    @staticmethod
    def _actor(value: Any) -> str:
        actor = text(value, 120)
        if not actor:
            raise ValueError("a named user is required")
        return actor

    def _audit(self, db: sqlite3.Connection, actor: str, event: str, entity_type: str, entity_id: str, data: dict[str, Any] | None = None) -> None:
        db.execute("INSERT INTO finance_audit(actor,event,entity_type,entity_id,data_json,created_at) VALUES(?,?,?,?,?,?)", (actor, event, entity_type, entity_id, json.dumps(data or {}, ensure_ascii=False, sort_keys=True), _now()))

    def create_account(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        actor = self._actor(actor)
        kind = text(values.get("kind", "bank"), 30).casefold()
        if kind not in ACCOUNT_KINDS:
            raise ValueError("account kind is invalid")
        name = text(values.get("name"), 200)
        if not name:
            raise ValueError("account name is required")
        account_id, ts = new_id("acc"), _now()
        row = {"account_id": account_id, "kind": kind, "name": name, "institution": text(values.get("institution"), 200), "iban": normalize_iban(values.get("iban")), "bic": text(values.get("bic"), 20).upper(), "currency": currency(values.get("currency", "EUR")), "owner": actor, "active": 1, "created_at": ts, "updated_at": ts}
        try:
            with self._db() as db:
                db.execute("INSERT INTO finance_account(account_id,kind,name,institution,iban,bic,currency,owner,active,created_at,updated_at) VALUES(:account_id,:kind,:name,:institution,:iban,:bic,:currency,:owner,:active,:created_at,:updated_at)", row)
                self._audit(db, actor, "account_created", "account", account_id, {"kind": kind, "name": name})
        except sqlite3.IntegrityError as exc:
            raise ValueError("account already exists for this IBAN") from exc
        return row

    def accounts(self, actor: str, *, is_admin: bool = False, active_only: bool = True) -> list[dict[str, Any]]:
        actor = self._actor(actor); where, params = [], []
        if not is_admin: where.append("owner=?"); params.append(actor)
        if active_only: where.append("active=1")
        sql = "SELECT * FROM finance_account" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY name COLLATE NOCASE,account_id"
        with self._db() as db: return [dict(row) for row in db.execute(sql, params).fetchall()]

    def account_by_iban(self, iban: str, actor: str, *, is_admin: bool = False) -> dict[str, Any] | None:
        normalized, actor = normalize_iban(iban), self._actor(actor)
        if not normalized: return None
        with self._db() as db:
            if is_admin: row = db.execute("SELECT * FROM finance_account WHERE iban=? ORDER BY created_at LIMIT 1", (normalized,)).fetchone()
            else: row = db.execute("SELECT * FROM finance_account WHERE owner=? AND iban=?", (actor, normalized)).fetchone()
        return dict(row) if row else None

    @contextmanager
    def statement_import_transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction for a selected statement, rows and audit."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def legacy_import_batch(self, account_id: str, digest: str, actor: str, *,
                            _transaction: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        """Read an owner-scoped legacy import without assigning an absent segment."""
        actor = self._actor(actor)
        with (nullcontext(_transaction) if _transaction is not None else self._db()) as db:
            row = db.execute("""SELECT b.* FROM finance_import_batch b
                JOIN finance_account a ON a.account_id=b.account_id
                WHERE a.owner=? AND b.account_id=? AND b.file_sha256=? AND b.statement_index=-1""",
                (actor, account_id, digest)).fetchone()
        return dict(row) if row else None

    def create_import_batch(self, account_id: str, values: dict[str, Any], actor: str, *,
                            legacy_batch_id: str = "", legacy_statement_index: int = -1,
                            _transaction: sqlite3.Connection | None = None) -> tuple[dict[str, Any], bool]:
        actor = self._actor(actor); digest = text(values.get("file_sha256"), 64).casefold()
        statement_index = values.get("statement_index", -1)
        if type(statement_index) is not int or statement_index < -1:
            raise ValueError("statement_index must be a nonnegative integer or legacy -1")
        if digest and not re.fullmatch(r"[0-9a-f]{64}", digest): raise ValueError("file_sha256 must be a SHA-256 digest")
        row = {"batch_id": new_id("batch"), "account_id": text(account_id, 100), "source_type": text(values.get("source_type", "file"), 40) or "file", "source_name": text(values.get("source_name"), 300), "file_sha256": digest, "period_start": iso_date(values.get("period_start"), "period_start", allow_empty=True), "period_end": iso_date(values.get("period_end"), "period_end", allow_empty=True), "statement_index": statement_index, "imported_by": actor, "imported_at": _now(), "row_count": max(0, int(values.get("row_count", 0) or 0)), "status": "imported"}
        with (nullcontext(_transaction) if _transaction is not None else self._db()) as db:
            if _transaction is None:
                db.execute("BEGIN IMMEDIATE")
            account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (row["account_id"],)).fetchone()
            if not account or str(account["owner"]) != actor: raise ValueError("account not found")
            if digest:
                existing = db.execute("SELECT * FROM finance_import_batch WHERE account_id=? AND file_sha256=? AND statement_index=?",
                                      (row["account_id"], digest, statement_index)).fetchone()
                if existing: return dict(existing), False
                if statement_index == -1:
                    # An unsegmented caller must never implicitly insert over
                    # an already known segment of the same original file.
                    existing = db.execute("SELECT * FROM finance_import_batch WHERE account_id=? AND file_sha256=?",
                                          (row["account_id"], digest)).fetchone()
                    if existing:
                        raise ValueError("Auszugsabschnitt muss eindeutig ausgewählt werden")
                else:
                    legacy = db.execute("SELECT * FROM finance_import_batch WHERE account_id=? AND file_sha256=? AND statement_index=-1",
                                        (row["account_id"], digest)).fetchone()
                    if legacy:
                        if legacy["batch_id"] != legacy_batch_id or legacy_statement_index < 0:
                            raise LegacyStatementAmbiguous("Altimport nicht eindeutig einem Auszugsabschnitt zuordenbar")
                        if legacy_statement_index == statement_index:
                            return dict(legacy), False
            db.execute("INSERT INTO finance_import_batch(batch_id,account_id,source_type,source_name,file_sha256,period_start,period_end,statement_index,imported_by,imported_at,row_count,status) VALUES(:batch_id,:account_id,:source_type,:source_name,:file_sha256,:period_start,:period_end,:statement_index,:imported_by,:imported_at,:row_count,:status)", row)
            self._audit(db, actor, "import_batch_created", "import_batch", row["batch_id"], {"account_id": row["account_id"], "file_sha256": digest})
        return row, True

    @staticmethod
    def _find_bank_duplicate(db: sqlite3.Connection, row: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        account_id = row["account_id"]
        if row["bank_transaction_id"]:
            existing = db.execute("SELECT * FROM finance_bank_transaction WHERE account_id=? AND bank_transaction_id=? ORDER BY created_at LIMIT 1", (account_id, row["bank_transaction_id"])).fetchone()
            if existing:
                return dict(existing), "existing"
        sender = incoming_duplicate_sender(row)
        reference_queries = (
            ("end_to_end_id", "SELECT transaction_id FROM finance_bank_transaction "
             "WHERE account_id=? AND end_to_end_id=? AND amount_cents=? AND booking_date=? AND currency=? "
             "AND (?='' OR counterparty_iban IN ('', ?)) LIMIT 1"),
            ("mandate_id", "SELECT transaction_id FROM finance_bank_transaction "
             "WHERE account_id=? AND mandate_id=? AND amount_cents=? AND booking_date=? AND currency=? "
             "AND (?='' OR counterparty_iban IN ('', ?)) LIMIT 1"),
        )
        for field, query in reference_queries:
            if not row[field]:
                continue
            likely = db.execute(query, (
                account_id, row[field], row["amount_cents"], row["booking_date"],
                currency(row.get("currency")), sender, sender,
            )).fetchone()
            if likely:
                return None, "likely_duplicate"
        possible = db.execute("SELECT transaction_id FROM finance_bank_transaction WHERE account_id=? AND fingerprint=? LIMIT 1", (account_id, row["fingerprint"])).fetchone()
        if possible:
            return None, "possible_duplicate"
        # Older MT940 imports swapped field 61 dates and used the value year
        # for the optional booking MMDD. Require the original field prefix as
        # evidence, not just two dates in reverse order. Warn, never merge.
        booking, effective = row.get("booking_date"), row.get("value_date")
        if booking and effective and booking != effective:
            legacy = transaction_fingerprint({
                **row, "booking_date": effective, "value_date": effective[:4] + booking[4:],
            })
            field_prefix = effective[2:].replace("-", "") + booking[5:].replace("-", "")
            possible = db.execute(
                "SELECT transaction_id FROM finance_bank_transaction WHERE account_id=? AND fingerprint=? "
                "AND CASE WHEN json_valid(raw_json) THEN substr(json_extract(raw_json, '$.mt940_61'), 1, 10) END=? LIMIT 1",
                (account_id, legacy, field_prefix),
            ).fetchone()
            if possible:
                return None, "possible_duplicate"
        return None, "distinct"

    def preview_bank_transaction_states(self, account_id: str, actor: str, transactions: list[dict[str, Any]]) -> list[str]:
        actor, account_id = self._actor(actor), text(account_id, 100)
        states = []
        # Only earlier rows that commit would insert participate in the preview.
        # Keep the overlay local to this statement; never write preview data.
        seen_ids: set[str] = set()
        seen_fingerprints: set[str] = set()
        seen_references: dict[tuple[str, str, int, str, str], set[str]] = {}
        with self._db() as db:
            db.execute("BEGIN")
            account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (account_id,)).fetchone()
            if not account or str(account["owner"]) != actor:
                raise ValueError("account not found")
            for transaction in transactions:
                row = {**transaction, "account_id": account_id}
                row["fingerprint"] = transaction_fingerprint(row)
                for field in ("bank_transaction_id", "end_to_end_id", "mandate_id"):
                    row[field] = text(row.get(field), 300)
                bank_id = row["bank_transaction_id"]
                _, state = self._find_bank_duplicate(db, row)
                if state == "existing" or (bank_id and bank_id in seen_ids):
                    states.append("existing")
                    continue
                sender = incoming_duplicate_sender(row)
                reference_keys = [
                    (field, row[field], row["amount_cents"], row["booking_date"], currency(row.get("currency")))
                    for field in ("end_to_end_id", "mandate_id") if row[field]
                ]
                # Mirror the persisted lookup: unknown senders are conservative,
                # but two different known incoming senders cannot match a reference.
                for key in reference_keys:
                    senders = seen_references.setdefault(key, set())
                    if senders and (not sender or "" in senders or sender in senders):
                        state = "likely_duplicate"
                    senders.add(sender)
                if state == "distinct" and row["fingerprint"] in seen_fingerprints:
                    state = "possible_duplicate"
                if bank_id:
                    seen_ids.add(bank_id)
                seen_fingerprints.add(row["fingerprint"])
                states.append("new" if state == "distinct" else "possible_duplicate")
        return states

    def import_bank_transaction(self, values: dict[str, Any], actor: str, *,
                                _transaction: sqlite3.Connection | None = None) -> tuple[dict[str, Any], str]:
        """Append bank raw data; fingerprints warn but never silently deduplicate."""
        actor = self._actor(actor); account_id = text(values.get("account_id"), 100)
        row = {"transaction_id": new_id("tx"), "account_id": account_id, "import_batch_id": text(values.get("import_batch_id"), 100), "booking_date": iso_date(values.get("booking_date"), "booking_date"), "value_date": iso_date(values.get("value_date"), "value_date", allow_empty=True), "amount_cents": signed_cents(values.get("amount_cents")), "currency": currency(values.get("currency", "EUR")), "counterparty_name": text(values.get("counterparty_name"), 300), "counterparty_iban": normalize_iban(values.get("counterparty_iban")), "purpose": text(values.get("purpose"), 2000), "bank_transaction_id": text(values.get("bank_transaction_id"), 300), "end_to_end_id": text(values.get("end_to_end_id"), 300), "mandate_id": text(values.get("mandate_id"), 300), "duplicate_state": "distinct", "raw_json": json.dumps(values.get("raw", {}), ensure_ascii=False, sort_keys=True, separators=(",", ":"))[:100000], "created_at": _now()}
        row["fingerprint"] = transaction_fingerprint(row)
        with (nullcontext(_transaction) if _transaction is not None else self._db()) as db:
            account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (account_id,)).fetchone()
            if not account or str(account["owner"]) != actor: raise ValueError("account not found")
            if row["import_batch_id"]:
                batch = db.execute("SELECT account_id FROM finance_import_batch WHERE batch_id=?", (row["import_batch_id"],)).fetchone()
                if not batch or str(batch["account_id"]) != account_id: raise ValueError("import batch does not belong to account")
            existing, duplicate_state = self._find_bank_duplicate(db, row)
            if existing is not None:
                return existing, "existing"
            row["duplicate_state"] = duplicate_state
            result = "created" if duplicate_state == "distinct" else "possible_duplicate"
            db.execute("INSERT INTO finance_bank_transaction(transaction_id,account_id,import_batch_id,booking_date,value_date,amount_cents,currency,counterparty_name,counterparty_iban,purpose,bank_transaction_id,end_to_end_id,mandate_id,fingerprint,duplicate_state,raw_json,created_at) VALUES(:transaction_id,:account_id,:import_batch_id,:booking_date,:value_date,:amount_cents,:currency,:counterparty_name,:counterparty_iban,:purpose,:bank_transaction_id,:end_to_end_id,:mandate_id,:fingerprint,:duplicate_state,:raw_json,:created_at)", row)
            self._audit(db, actor, "bank_transaction_imported", "bank_transaction", row["transaction_id"], {"account_id": account_id, "duplicate_state": row["duplicate_state"]})
        return row, result

    def latest_bank_booking_date(self, account_id: str, actor: str) -> str:
        actor = self._actor(actor); account_id = text(account_id, 100)
        with self._db() as db:
            account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (account_id,)).fetchone()
            if not account or str(account["owner"]) != actor: raise ValueError("account not found")
            row = db.execute("SELECT MAX(booking_date) AS latest FROM finance_bank_transaction WHERE account_id=?", (account_id,)).fetchone()
        return str(row["latest"] or "")

    def fingerprint_counts(self, account_id: str, actor: str, *, start_date: str, end_date: str) -> dict[str, int]:
        actor = self._actor(actor); account_id = text(account_id, 100)
        start = iso_date(start_date, "start_date"); end = iso_date(end_date, "end_date")
        with self._db() as db:
            account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (account_id,)).fetchone()
            if not account or str(account["owner"]) != actor: raise ValueError("account not found")
            rows = db.execute("""SELECT fingerprint,COUNT(*) AS n FROM finance_bank_transaction
                                 WHERE account_id=? AND booking_date>=? AND booking_date<=?
                                 GROUP BY fingerprint""", (account_id, start, end)).fetchall()
        return {str(row["fingerprint"]): int(row["n"]) for row in rows}

    def update_bank_connection_status(self, connection_id: str, actor: str, status: str, *, error: str = "", successful: bool = False) -> dict[str, Any]:
        actor = self._actor(actor); status = text(status, 40).casefold()
        if status not in BANK_CONNECTION_STATUSES: raise ValueError("bank connection status is invalid")
        self.bank_connection(connection_id, actor)
        ts = _now()
        with self._db() as db:
            db.execute("""UPDATE finance_bank_connection SET status=?,last_error=?,last_successful_sync=CASE WHEN ? THEN ? ELSE last_successful_sync END,updated_at=?
                          WHERE connection_id=? AND owner=?""",
                       (status, text(error, 1000), 1 if successful else 0, ts, ts, connection_id, actor))
            self._audit(db, actor, "bank_connection_status_changed", "bank_connection", connection_id, {"status": status, "successful": successful})
            row = db.execute("SELECT * FROM finance_bank_connection WHERE connection_id=? AND owner=?", (connection_id, actor)).fetchone()
        return dict(row)

    def create_fints_challenge(
        self,
        connection_id: str,
        payload: dict[str, Any],
        actor: str,
        *,
        now: int | None = None,
    ) -> str:
        """Store a bounded, encrypted read-only FinTS challenge for one user."""
        actor = self._actor(actor)
        connection_id = text(connection_id, 100)
        if not connection_id:
            raise ValueError("FinTS-SCA-Sitzung ist ungültig")
        payload = _validated_fints_challenge_payload(payload)
        serialized = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        if len(serialized.encode("utf-8")) > MAX_FINTS_CHALLENGE_PAYLOAD_BYTES:
            raise ValueError("FinTS-SCA-Zustand ist zu groß")

        from .security_controls import protect_value
        encrypted_payload = protect_value(serialized, FINTS_CHALLENGE_PURPOSE)
        if not encrypted_payload.startswith("enc:v1:"):
            raise RuntimeError("FinTS-SCA-Zustand wurde nicht verschlüsselt")
        timestamp = int(time.time() if now is None else now)
        expires_at = timestamp + FINTS_CHALLENGE_TTL_SECONDS
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        failure = ""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM finance_fints_challenge WHERE expires_at<=?", (timestamp,))
            connection = db.execute(
                "SELECT provider,status FROM finance_bank_connection WHERE connection_id=? AND owner=?",
                (connection_id, actor),
            ).fetchone()
            if not connection:
                failure = "Bankverbindung nicht gefunden"
            elif str(connection["provider"]).casefold() != "fints":
                failure = "Bankverbindung ist keine FinTS-Verbindung"
            elif str(connection["status"]).casefold() == "disabled":
                failure = "Bankverbindung ist deaktiviert"
            elif not _fints_challenge_mapping_bindings_match(db, connection_id, payload):
                failure = "FinTS-Kontozuordnung wurde nicht gefunden oder geändert"
            else:
                owner_count = db.execute(
                    "SELECT COUNT(*) AS count FROM finance_fints_challenge WHERE owner=?",
                    (actor,),
                ).fetchone()
                total_count = db.execute(
                    "SELECT COUNT(*) AS count FROM finance_fints_challenge",
                ).fetchone()
                if int(owner_count["count"]) >= MAX_ACTIVE_FINTS_CHALLENGES_PER_USER:
                    failure = "Zu viele offene FinTS-Freigaben; bitte eine bestehende Sitzung abschließen"
                elif int(total_count["count"]) >= MAX_ACTIVE_FINTS_CHALLENGES:
                    failure = "FinTS-Freigabe-Warteschlange ist ausgelastet; bitte später erneut versuchen"
                else:
                    db.execute(
                        "INSERT INTO finance_fints_challenge "
                        "(token_hash,owner,connection_id,operation,payload,created_at,expires_at) "
                        "VALUES(?,?,?,?,?,?,?)",
                        (token_hash, actor, connection_id, payload["operation"], encrypted_payload, timestamp, expires_at),
                    )
                    self._audit(
                        db, actor, "fints_challenge_created", "fints_challenge", connection_id,
                        {"operation": payload["operation"], "expires_at": expires_at},
                    )
        if failure:
            raise ValueError(failure)
        return token

    def consume_fints_challenge(
        self,
        token: str,
        connection_id: str,
        actor: str,
        *,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Atomically consume an owner-bound token and decrypt its short-lived state."""
        actor = self._actor(actor)
        connection_id = text(connection_id, 100)
        token = str(token or "")
        if not connection_id or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            raise ValueError("FinTS-SCA-Sitzung ist ungültig oder abgelaufen")
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        timestamp = int(time.time() if now is None else now)
        encrypted_payload = ""
        stored_operation = ""
        missing = expired = False
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT operation,payload,expires_at FROM finance_fints_challenge "
                "WHERE token_hash=? AND owner=? AND connection_id=?",
                (token_hash, actor, connection_id),
            ).fetchone()
            if row is None:
                missing = True
            elif int(row["expires_at"]) <= timestamp:
                db.execute("DELETE FROM finance_fints_challenge WHERE token_hash=?", (token_hash,))
                expired = True
            else:
                connection = db.execute(
                    "SELECT provider,status FROM finance_bank_connection WHERE connection_id=? AND owner=?",
                    (connection_id, actor),
                ).fetchone()
                if (
                    not connection
                    or str(connection["provider"]).casefold() != "fints"
                    or str(connection["status"]).casefold() == "disabled"
                ):
                    db.execute("DELETE FROM finance_fints_challenge WHERE token_hash=?", (token_hash,))
                    missing = True
                else:
                    stored_operation = str(row["operation"])
                    encrypted_payload = str(row["payload"])
                    db.execute("DELETE FROM finance_fints_challenge WHERE token_hash=?", (token_hash,))
                    self._audit(
                        db, actor, "fints_challenge_consumed", "fints_challenge", connection_id,
                        {"operation": str(row["operation"])},
                    )
        if missing or expired:
            raise ValueError("FinTS-SCA-Sitzung ist ungültig oder abgelaufen; bitte erneut starten")
        if not encrypted_payload.startswith("enc:v1:"):
            raise ValueError("FinTS-SCA-Sitzung ist ungültig; bitte erneut starten")
        from cryptography.exceptions import InvalidTag
        from .security_controls import unprotect_value
        try:
            payload = json.loads(unprotect_value(encrypted_payload, FINTS_CHALLENGE_PURPOSE))
        except (InvalidTag, ValueError, TypeError, UnicodeError) as exc:
            raise ValueError("FinTS-SCA-Sitzung ist beschädigt; bitte erneut starten") from exc
        try:
            payload = _validated_fints_challenge_payload(payload)
        except ValueError as exc:
            raise ValueError("FinTS-SCA-Sitzung enthält ungültige Daten; bitte erneut starten") from exc
        if payload["operation"] != stored_operation:
            raise ValueError("FinTS-SCA-Sitzung enthält einen ungültigen Vorgang; bitte erneut starten")
        with self._db() as db:
            if not _fints_challenge_mapping_bindings_match(db, connection_id, payload):
                raise ValueError("FinTS-SCA-Sitzung enthält eine ungültige Kontozuordnung; bitte erneut starten")
        return payload

    def bank_transaction(self, transaction_id: str, actor: str) -> dict[str, Any]:
        actor = self._actor(actor)
        with self._db() as db:
            row = db.execute("""SELECT t.* FROM finance_bank_transaction t
                                JOIN finance_account a ON a.account_id=t.account_id
                                WHERE t.transaction_id=? AND a.owner=?""",
                             (text(transaction_id, 100), actor)).fetchone()
        if not row: raise ValueError("bank transaction not found")
        return dict(row)

    def statement_period_summaries(self, actor: str) -> dict[str, dict[str, str]]:
        """Latest known recorded import interval for each own active account.

        Import intervals may reflect dates on imported rows, not continuous bank
        coverage or a balance. No import and an undated import are distinct.
        """
        with self._db() as db:
            rows = db.execute("""
                WITH ranked AS (
                    SELECT a.account_id, b.batch_id, b.period_start, b.period_end,
                           CASE WHEN b.period_start <> '' AND b.period_end <> ''
                                     AND b.period_start <= b.period_end THEN 1 ELSE 0 END AS known,
                           ROW_NUMBER() OVER (
                               PARTITION BY a.account_id
                               ORDER BY CASE WHEN b.period_start <> '' AND b.period_end <> ''
                                                  AND b.period_start <= b.period_end THEN 1 ELSE 0 END DESC,
                                        b.period_end DESC, b.period_start DESC,
                                        b.imported_at DESC, b.batch_id DESC
                           ) AS rank
                    FROM finance_account a
                    LEFT JOIN finance_import_batch b ON b.account_id=a.account_id
                    WHERE a.owner=? AND a.active=1
                )
                SELECT account_id, batch_id, period_start, period_end, known
                FROM ranked WHERE rank=1
            """, (self._actor(actor),)).fetchall()
        return {
            row["account_id"]: {
                "state": "known" if row["known"] else ("unknown" if row["batch_id"] else "none"),
                "period_start": row["period_start"] if row["known"] else "",
                "period_end": row["period_end"] if row["known"] else "",
            }
            for row in rows
        }

    def statement_imports(self, account_id: str, actor: str, *, batch_id: str = "") -> list[dict[str, Any]]:
        """List bounded import metadata, never file paths or contents."""
        with self._db() as db:
            rows = db.execute("""
                SELECT b.batch_id, b.source_name, b.period_start, b.period_end, b.row_count
                FROM finance_import_batch b
                JOIN finance_account a ON a.account_id=b.account_id
                WHERE a.owner=? AND a.active=1 AND b.account_id=? AND (?='' OR b.batch_id=?)
                ORDER BY b.imported_at DESC, b.batch_id DESC LIMIT 25
            """, (self._actor(actor), account_id, batch_id, batch_id)).fetchall()
        return [dict(row) for row in rows]

    def booking_import_origins(self, account_id: str, actor: str, batch_ids: set[str]) -> dict[str, dict[str, Any]]:
        """Read only the import references present on the current booking page."""
        if not batch_ids:
            return {}
        if len(batch_ids) > BANK_BOOKING_PAGE_SIZE:
            raise ValueError("too many booking import references")
        # A fixed number of bound variables makes the read bounded independently of input.
        values = (*sorted(batch_ids), *([""] * (BANK_BOOKING_PAGE_SIZE - len(batch_ids))))
        with self._db() as db:
            rows = db.execute(
                """SELECT b.batch_id, b.source_type, b.source_name
                   FROM finance_import_batch b JOIN finance_account a ON a.account_id=b.account_id
                   WHERE a.owner=? AND a.active=1 AND b.account_id=? AND b.batch_id IN (
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
                   )""",
                (self._actor(actor), account_id, *values),
            ).fetchall()
        return {row["batch_id"]: dict(row) for row in rows}

    def booking_match_amounts(self, account_id: str, actor: str, transaction_ids: set[str]) -> dict[str, int]:
        """Read confirmed amounts only, scoped to the current account and bounded page."""
        if not transaction_ids:
            return {}
        if len(transaction_ids) > BANK_BOOKING_PAGE_SIZE:
            raise ValueError("too many booking references")
        values = (*sorted(transaction_ids), *([""] * (BANK_BOOKING_PAGE_SIZE - len(transaction_ids))))
        with self._db() as db:
            rows = db.execute(
                """SELECT t.transaction_id, COALESCE(SUM(m.allocated_cents), 0) AS allocated
                   FROM finance_bank_transaction t
                   JOIN finance_account a ON a.account_id=t.account_id
                   LEFT JOIN finance_transaction_match m ON m.transaction_id=t.transaction_id
                        AND m.owner=a.owner AND m.state='confirmed'
                   WHERE a.owner=? AND a.active=1 AND t.account_id=? AND t.transaction_id IN (
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                       ?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?
                   )
                   GROUP BY t.transaction_id""",
                (self._actor(actor), account_id, *values),
            ).fetchall()
        return {row["transaction_id"]: int(row["allocated"]) for row in rows}

    def bank_transactions(self, account_id: str, actor: str, *, limit: int = 500, offset: int = 0,
                          booking_from: str = "", booking_to: str = "",
                          import_batch_id: str = "") -> list[dict[str, Any]]:
        actor, limit = self._actor(actor), max(1, min(int(limit), 5000))
        with self._db() as db:
            account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (text(account_id, 100),)).fetchone()
            if not account or str(account["owner"]) != actor: raise ValueError("account not found")
            start = iso_date(booking_from, "booking_from") if booking_from else ""
            end = iso_date(booking_to, "booking_to") if booking_to else "9999-12-31"
            rows = db.execute("""SELECT * FROM finance_bank_transaction
                WHERE account_id=? AND booking_date>=? AND booking_date<=?
                  AND (?='' OR import_batch_id=?)
                ORDER BY booking_date DESC, created_at DESC, transaction_id DESC LIMIT ? OFFSET ?""",
                (account_id, start, end, import_batch_id, import_batch_id, limit, max(0, int(offset)))).fetchall()
        return [dict(row) for row in rows]

    def create_entry(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        actor = self._actor(actor); direction = text(values.get("direction"), 20).casefold(); status = text(values.get("status", "paid"), 30).casefold(); source_type = text(values.get("source_type", "manual"), 40).casefold() or "manual"
        if direction not in ENTRY_DIRECTIONS: raise ValueError("entry direction is invalid")
        if status not in ENTRY_STATUSES: raise ValueError("entry status is invalid")
        if source_type not in SOURCE_TYPES: raise ValueError("entry source type is invalid")
        description = text(values.get("description"), 500)
        if not description: raise ValueError("entry description is required")
        tax_year_raw = values.get("tax_year"); tax_year = None if tax_year_raw in {None, ""} else int(tax_year_raw)
        if tax_year is not None and not 1900 <= tax_year <= 2200: raise ValueError("tax_year is outside the supported range")
        ts = _now(); row = {"entry_id": new_id("entry"), "owner": actor, "account_id": text(values.get("account_id"), 100), "direction": direction, "amount_cents": positive_cents(values.get("amount_cents")), "currency": currency(values.get("currency", "EUR")), "booking_date": iso_date(values.get("booking_date"), "booking_date"), "value_date": iso_date(values.get("value_date"), "value_date", allow_empty=True), "description": description, "category": text(values.get("category"), 120), "source_type": source_type, "source_id": text(values.get("source_id"), 200), "status": status, "tax_year": tax_year, "created_at": ts, "updated_at": ts}
        try:
            with self._db() as db:
                if row["account_id"]:
                    account = db.execute("SELECT owner FROM finance_account WHERE account_id=?", (row["account_id"],)).fetchone()
                    if not account or str(account["owner"]) != actor: raise ValueError("account not found")
                db.execute("INSERT INTO finance_entry(entry_id,owner,account_id,direction,amount_cents,currency,booking_date,value_date,description,category,source_type,source_id,status,tax_year,created_at,updated_at) VALUES(:entry_id,:owner,:account_id,:direction,:amount_cents,:currency,:booking_date,:value_date,:description,:category,:source_type,:source_id,:status,:tax_year,:created_at,:updated_at)", row)
                self._audit(db, actor, "entry_created", "entry", row["entry_id"], {"source_type": source_type, "source_id": row["source_id"]})
        except sqlite3.IntegrityError as exc: raise ValueError("source is already linked to another finance entry") from exc
        return row

    def entries(self, actor: str, *, year: int | None = None, is_admin: bool = False, limit: int = 1000) -> list[dict[str, Any]]:
        actor, limit = self._actor(actor), max(1, min(int(limit), 5000)); where, params = [], []
        if not is_admin: where.append("owner=?"); params.append(actor)
        if year is not None: where.append("booking_date>=? AND booking_date<?"); params.extend([f"{int(year):04d}-01-01", f"{int(year)+1:04d}-01-01"])
        sql = "SELECT * FROM finance_entry" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY booking_date DESC,created_at DESC,entry_id DESC LIMIT ?"; params.append(limit)
        with self._db() as db: rows = db.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def set_tags(self, entry_id: str, labels: list[str], actor: str) -> list[str]:
        actor = self._actor(actor); normalized: list[str] = []
        for value in labels:
            label = text(value, 80)
            if not label or not TAG_RE.fullmatch(label): raise ValueError("tag is invalid")
            if label.casefold() not in {item.casefold() for item in normalized}: normalized.append(label)
        with self._db() as db:
            entry = db.execute("SELECT owner FROM finance_entry WHERE entry_id=?", (text(entry_id, 100),)).fetchone()
            if not entry or str(entry["owner"]) != actor: raise ValueError("entry not found")
            db.execute("DELETE FROM finance_entry_tag WHERE entry_id=?", (entry_id,))
            for label in normalized:
                tag = db.execute("SELECT tag_id FROM finance_tag WHERE owner=? AND label=? COLLATE NOCASE", (actor, label)).fetchone(); tag_id = str(tag["tag_id"]) if tag else new_id("tag")
                if not tag: db.execute("INSERT INTO finance_tag(tag_id,owner,label,created_at) VALUES(?,?,?,?)", (tag_id, actor, label, _now()))
                db.execute("INSERT INTO finance_entry_tag(entry_id,tag_id) VALUES(?,?)", (entry_id, tag_id))
            self._audit(db, actor, "entry_tags_replaced", "entry", entry_id, {"tags": normalized})
        return normalized

    def replace_allocations(self, entry_id: str, allocations: list[dict[str, Any]], actor: str) -> list[dict[str, Any]]:
        actor = self._actor(actor); prepared: list[dict[str, Any]] = []; modes: set[str] = set(); total_amount = total_bp = 0
        with self._db() as db:
            entry = db.execute("SELECT owner,amount_cents FROM finance_entry WHERE entry_id=?", (text(entry_id, 100),)).fetchone()
            if not entry or str(entry["owner"]) != actor: raise ValueError("entry not found")
            for value in allocations:
                target_type, target_id = text(value.get("target_type"), 30).casefold(), text(value.get("target_id"), 120)
                if target_type not in ALLOCATION_TARGETS or not target_id: raise ValueError("allocation target is invalid")
                amount, share = value.get("amount_cents"), value.get("share_basis_points")
                if (amount in {None, ""}) == (share in {None, ""}): raise ValueError("allocation requires either amount_cents or share_basis_points")
                row = {"allocation_id": new_id("alloc"), "entry_id": entry_id, "target_type": target_type, "target_id": target_id, "label": text(value.get("label"), 200), "amount_cents": None, "share_basis_points": None, "created_at": _now()}
                if amount not in {None, ""}: row["amount_cents"] = positive_cents(amount, "allocation amount"); total_amount += int(row["amount_cents"]); modes.add("amount")
                else:
                    points = int(share)
                    if points <= 0 or points > 10_000: raise ValueError("share_basis_points is outside the supported range")
                    row["share_basis_points"] = points; total_bp += points; modes.add("share")
                prepared.append(row)
            if len(modes) > 1: raise ValueError("allocation modes cannot be mixed")
            if total_amount > int(entry["amount_cents"]): raise ValueError("allocated amount exceeds entry amount")
            if total_bp > 10_000: raise ValueError("allocated share exceeds 100 percent")
            db.execute("DELETE FROM finance_allocation WHERE entry_id=?", (entry_id,))
            for row in prepared: db.execute("INSERT INTO finance_allocation(allocation_id,entry_id,target_type,target_id,label,amount_cents,share_basis_points,created_at) VALUES(:allocation_id,:entry_id,:target_type,:target_id,:label,:amount_cents,:share_basis_points,:created_at)", row)
            self._audit(db, actor, "entry_allocations_replaced", "entry", entry_id, {"count": len(prepared), "mode": next(iter(modes), "none")})
        return prepared

    def create_obligation(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        actor = self._actor(actor)
        kind = text(values.get("kind", "other"), 30).casefold()
        recurrence = text(values.get("recurrence_unit", "monthly"), 20).casefold()
        direction = text(values.get("direction", "expense"), 20).casefold()
        if kind not in OBLIGATION_KINDS: raise ValueError("obligation kind is invalid")
        if recurrence not in RECURRENCE_UNITS: raise ValueError("recurrence unit is invalid")
        if direction not in {"income", "expense"}: raise ValueError("obligation direction is invalid")
        name = text(values.get("name"), 200)
        if not name: raise ValueError("obligation name is required")
        interval_count = int(values.get("interval_count", 1) or 1)
        if not 1 <= interval_count <= 120: raise ValueError("interval_count is outside the supported range")
        due_raw = values.get("due_day")
        due_day = None if due_raw in {None, ""} else int(due_raw)
        if due_day is not None and not 1 <= due_day <= 31: raise ValueError("due_day is outside the supported range")
        starts_on = iso_date(values.get("starts_on"), "starts_on")
        ends_on = iso_date(values.get("ends_on"), "ends_on", allow_empty=True)
        if ends_on and ends_on < starts_on: raise ValueError("ends_on cannot be before starts_on")
        ts = _now()
        row = {"obligation_id": new_id("obl"), "owner": actor, "name": name, "kind": kind,
               "direction": direction, "amount_cents": positive_cents(values.get("amount_cents")),
               "currency": currency(values.get("currency", "EUR")), "recurrence_unit": recurrence,
               "interval_count": interval_count, "due_day": due_day, "starts_on": starts_on,
               "ends_on": ends_on, "category": text(values.get("category"), 120),
               "counterparty_name": text(values.get("counterparty_name"), 300),
               "counterparty_iban": normalize_iban(values.get("counterparty_iban")),
               "reference": text(values.get("reference"), 300),
               "contract_document_id": text(values.get("contract_document_id"), 200),
               "active": 1, "created_at": ts, "updated_at": ts}
        with self._db() as db:
            db.execute("""INSERT INTO finance_obligation(obligation_id,owner,name,kind,direction,amount_cents,currency,recurrence_unit,interval_count,due_day,starts_on,ends_on,category,counterparty_name,counterparty_iban,reference,contract_document_id,active,created_at,updated_at)
                          VALUES(:obligation_id,:owner,:name,:kind,:direction,:amount_cents,:currency,:recurrence_unit,:interval_count,:due_day,:starts_on,:ends_on,:category,:counterparty_name,:counterparty_iban,:reference,:contract_document_id,:active,:created_at,:updated_at)""", row)
            self._audit(db, actor, "obligation_created", "obligation", row["obligation_id"], {"kind": kind, "recurrence": recurrence})
        return row

    def obligations(self, actor: str, *, active_only: bool = True) -> list[dict[str, Any]]:
        actor = self._actor(actor)
        sql = "SELECT * FROM finance_obligation WHERE owner=?"
        params: list[Any] = [actor]
        if active_only: sql += " AND active=1"
        sql += " ORDER BY name COLLATE NOCASE,obligation_id"
        with self._db() as db: return [dict(row) for row in db.execute(sql, params).fetchall()]

    def update_obligation(self, obligation_id: str, values: dict[str, Any], actor: str) -> dict[str, Any]:
        """Update one actor-owned recurring commitment without changing its history."""
        actor = self._actor(actor)
        kind = text(values.get("kind", "other"), 30).casefold()
        recurrence = text(values.get("recurrence_unit", "monthly"), 20).casefold()
        direction = text(values.get("direction", "expense"), 20).casefold()
        if kind not in OBLIGATION_KINDS: raise ValueError("obligation kind is invalid")
        if recurrence not in RECURRENCE_UNITS: raise ValueError("recurrence unit is invalid")
        if direction not in {"income", "expense"}: raise ValueError("obligation direction is invalid")
        name = text(values.get("name"), 200)
        if not name: raise ValueError("obligation name is required")
        try: interval_count = int(values.get("interval_count", 1) or 1)
        except (TypeError, ValueError) as exc: raise ValueError("interval_count must be a number") from exc
        if not 1 <= interval_count <= 120: raise ValueError("interval_count is outside the supported range")
        due_raw = values.get("due_day")
        try: due_day = None if due_raw in {None, ""} else int(due_raw)
        except (TypeError, ValueError) as exc: raise ValueError("due_day must be a number") from exc
        if due_day is not None and not 1 <= due_day <= 31: raise ValueError("due_day is outside the supported range")
        starts_on = iso_date(values.get("starts_on"), "starts_on")
        ends_on = iso_date(values.get("ends_on"), "ends_on", allow_empty=True)
        if ends_on and ends_on < starts_on: raise ValueError("ends_on cannot be before starts_on")
        row = {"obligation_id": text(obligation_id, 100), "name": name, "kind": kind,
               "direction": direction, "amount_cents": positive_cents(values.get("amount_cents")),
               "currency": currency(values.get("currency", "EUR")), "recurrence_unit": recurrence,
               "interval_count": interval_count, "due_day": due_day, "starts_on": starts_on,
               "ends_on": ends_on, "category": text(values.get("category"), 120),
               "counterparty_name": text(values.get("counterparty_name"), 300),
               "counterparty_iban": normalize_iban(values.get("counterparty_iban")),
               "reference": text(values.get("reference"), 300),
               "contract_document_id": text(values.get("contract_document_id"), 200), "updated_at": _now()}
        with self._db() as db:
            existing = db.execute("SELECT * FROM finance_obligation WHERE obligation_id=?", (row["obligation_id"],)).fetchone()
            if not existing or str(existing["owner"]) != actor: raise ValueError("obligation not found")
            # These two optional links are intentionally omitted from the simple edit form;
            # preserve them unless an explicit value is submitted.
            if "counterparty_iban" not in values: row["counterparty_iban"] = existing["counterparty_iban"]
            if "contract_document_id" not in values: row["contract_document_id"] = existing["contract_document_id"]
            db.execute("""UPDATE finance_obligation SET name=:name,kind=:kind,direction=:direction,
                       amount_cents=:amount_cents,currency=:currency,recurrence_unit=:recurrence_unit,
                       interval_count=:interval_count,due_day=:due_day,starts_on=:starts_on,ends_on=:ends_on,
                       category=:category,counterparty_name=:counterparty_name,counterparty_iban=:counterparty_iban,
                       reference=:reference,contract_document_id=:contract_document_id,updated_at=:updated_at
                       WHERE obligation_id=:obligation_id AND owner=:owner""", {**row, "owner": actor})
            self._audit(db, actor, "obligation_updated", "obligation", row["obligation_id"], {"kind": kind, "recurrence": recurrence})
            updated = db.execute("SELECT * FROM finance_obligation WHERE obligation_id=? AND owner=?", (row["obligation_id"], actor)).fetchone()
        return dict(updated)

    def set_obligation_active(self, obligation_id: str, active: bool, actor: str) -> None:
        actor = self._actor(actor)
        obligation_id = text(obligation_id, 100)
        with self._db() as db:
            existing = db.execute("SELECT active FROM finance_obligation WHERE obligation_id=? AND owner=?", (obligation_id, actor)).fetchone()
            if not existing: raise ValueError("obligation not found")
            db.execute("UPDATE finance_obligation SET active=?,updated_at=? WHERE obligation_id=? AND owner=?", (int(bool(active)), _now(), obligation_id, actor))
            self._audit(db, actor, "obligation_activated" if active else "obligation_deactivated", "obligation", obligation_id, {})

    def confirm_transaction_match(self, transaction_id: str, source_type: str, source_id: str, actor: str, *, score: int = 0, allocated_cents: int = 0, note: str = "") -> dict[str, Any]:
        from .eur_store import EurReceiptStore
        from .file_lock import exclusive_file_lock
        from .finance_eur_receipts import SOURCE_TYPE, eligible_cents

        actor = self._actor(actor); source_type = text(source_type, 40).casefold(); source_id = text(source_id, 200)
        if source_type not in SOURCE_TYPES | {SOURCE_TYPE} or source_type in {"manual", "bank_transaction", "internal_allocation"}:
            raise ValueError("match source type is invalid")
        if not source_id: raise ValueError("match source id is required")
        score = max(0, min(int(score), 100))
        receipts = EurReceiptStore(self.root) if source_type == SOURCE_TYPE else None
        # Keep receipt validation in the same lock order as receipt editing.
        with (exclusive_file_lock(receipts.lock) if receipts else nullcontext()), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            tx = db.execute("""SELECT t.* FROM finance_bank_transaction t
                               JOIN finance_account a ON a.account_id=t.account_id
                               WHERE t.transaction_id=? AND a.owner=?""", (text(transaction_id, 100), actor)).fetchone()
            if not tx: raise ValueError("bank transaction not found")
            tx_total = abs(int(tx["amount_cents"]))
            allocated_cents = int(allocated_cents or tx_total)
            if allocated_cents <= 0: raise ValueError("allocated amount must be positive")
            existing = db.execute("SELECT * FROM finance_transaction_match WHERE owner=? AND transaction_id=? AND source_type=? AND source_id=?", (actor, transaction_id, source_type, source_id)).fetchone()
            if existing: return dict(existing)
            if receipts is not None:
                receipt = receipts.get(source_id, actor)
                used_receipt = db.execute(
                    "SELECT COALESCE(SUM(allocated_cents),0) FROM finance_transaction_match "
                    "WHERE owner=? AND source_type=? AND source_id=? AND state='confirmed'",
                    (actor, SOURCE_TYPE, source_id),
                ).fetchone()[0]
                if int(used_receipt) + allocated_cents > eligible_cents(receipt, tx):
                    raise ValueError("Zuordnungsbetrag, Währung oder Richtung passt nicht zum Beleg")
            used = int(db.execute("SELECT COALESCE(SUM(allocated_cents),0) AS total FROM finance_transaction_match WHERE owner=? AND transaction_id=? AND state='confirmed'", (actor, transaction_id)).fetchone()["total"])
            if used + allocated_cents > tx_total:
                raise ValueError("allocated amount exceeds bank transaction")
            row = {"match_id": new_id("match"), "owner": actor, "transaction_id": transaction_id,
                   "source_type": source_type, "source_id": source_id, "score": score, "allocated_cents": allocated_cents,
                   "state": "confirmed", "note": text(note, 500), "created_at": _now()}
            db.execute("""INSERT INTO finance_transaction_match(match_id,owner,transaction_id,source_type,source_id,score,allocated_cents,state,note,created_at)
                          VALUES(:match_id,:owner,:transaction_id,:source_type,:source_id,:score,:allocated_cents,:state,:note,:created_at)""", row)
            self._audit(db, actor, "transaction_match_confirmed", "bank_transaction", transaction_id, {"source_type": source_type, "source_id": source_id, "score": score, "allocated_cents": allocated_cents})
        return row

    def eur_receipt_matches(self, actor: str, receipt_id: str = "") -> list[dict[str, Any]]:
        from .finance_eur_receipts import SOURCE_TYPE

        actor = self._actor(actor)
        selected_id = text(receipt_id, 200)
        with self._db() as db:
            rows = db.execute(
                """SELECT m.source_id,m.transaction_id,m.allocated_cents,t.booking_date
                   FROM finance_transaction_match m
                   JOIN finance_bank_transaction t ON t.transaction_id=m.transaction_id
                   JOIN finance_account a ON a.account_id=t.account_id
                   WHERE m.owner=? AND a.owner=? AND m.source_type=? AND m.state='confirmed'
                     AND (?=0 OR m.source_id=?)
                   ORDER BY t.booking_date,m.transaction_id""",
                (actor, actor, SOURCE_TYPE, bool(receipt_id), selected_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def journal_receipt_matches(self, actor: str, start: str, end: str) -> list[dict[str, Any]]:
        """Read confirmed allocations to journal booking IDs for one bank-date period."""
        actor = self._actor(actor)
        with self._db() as db:
            rows = db.execute(
                """SELECT m.match_id,m.source_id,m.transaction_id,m.allocated_cents,
                          t.booking_date,t.amount_cents,t.currency
                   FROM finance_transaction_match m
                   JOIN finance_bank_transaction t ON t.transaction_id=m.transaction_id
                   JOIN finance_account a ON a.account_id=t.account_id
                   WHERE m.owner=? AND a.owner=? AND m.source_type='receipt' AND m.state='confirmed'
                     AND t.booking_date BETWEEN ? AND ?
                   ORDER BY t.booking_date,m.transaction_id,m.match_id""",
                (actor, actor, start, end),
            ).fetchall()
        return [dict(row) for row in rows]

    def transaction_match_allocation(self, transaction_id: str, actor: str) -> dict[str, int]:
        transaction = self.bank_transaction(transaction_id, actor)
        matches = self.transaction_matches(transaction_id, actor)
        total = abs(int(transaction["amount_cents"]))
        allocated = sum(int(item.get("allocated_cents") or 0) for item in matches if item.get("state") == "confirmed")
        return {"total_cents": total, "allocated_cents": allocated, "remaining_cents": max(0, total - allocated)}

    def transaction_matches(self, transaction_id: str, actor: str) -> list[dict[str, Any]]:
        actor = self._actor(actor)
        with self._db() as db:
            rows = db.execute("SELECT * FROM finance_transaction_match WHERE owner=? AND transaction_id=? ORDER BY created_at,match_id", (actor, text(transaction_id, 100))).fetchall()
        return [dict(row) for row in rows]

    def save_bank_connection(self, values: dict[str, Any], actor: str) -> dict[str, Any]:
        """Persist connection metadata only. PIN and TAN are deliberately unsupported."""
        actor = self._actor(actor)
        forbidden_tokens = ("pin", "tan", "password", "secret")
        forbidden = [
            str(key) for key, value in values.items()
            if value not in {None, ""} and any(token in str(key).casefold() for token in forbidden_tokens)
        ]
        if forbidden:
            raise ValueError("PIN, TAN and banking secrets must never be stored")
        provider = text(values.get("provider"), 30).casefold()
        login_id = text(values.get("login_id"), 200)
        if not provider or not login_id: raise ValueError("provider and login_id are required")
        status = text(values.get("status", "configured"), 40).casefold()
        if status not in BANK_CONNECTION_STATUSES: raise ValueError("bank connection status is invalid")
        institution = text(values.get("institution"), 200)
        with self._db() as db:
            existing = db.execute("SELECT * FROM finance_bank_connection WHERE owner=? AND provider=? AND institution=? AND login_id=?", (actor, provider, institution, login_id)).fetchone()
            if existing: return dict(existing)
            ts = _now(); row = {"connection_id": new_id("bank"), "owner": actor, "provider": provider,
                "institution": institution, "bank_code": text(values.get("bank_code"), 20), "endpoint": text(values.get("endpoint"), 500), "login_id": login_id,
                "status": status, "last_successful_sync": None, "last_error": "", "created_at": ts, "updated_at": ts}
            db.execute("""INSERT INTO finance_bank_connection(connection_id,owner,provider,institution,bank_code,endpoint,login_id,status,last_successful_sync,last_error,created_at,updated_at)
                          VALUES(:connection_id,:owner,:provider,:institution,:bank_code,:endpoint,:login_id,:status,:last_successful_sync,:last_error,:created_at,:updated_at)""", row)
            self._audit(db, actor, "bank_connection_created", "bank_connection", row["connection_id"], {"provider": provider, "institution": institution})
        return row

    def bank_connections(self, actor: str) -> list[dict[str, Any]]:
        actor = self._actor(actor)
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM finance_bank_connection WHERE owner=? ORDER BY institution COLLATE NOCASE,connection_id", (actor,)).fetchall()]

    def bank_connection(self, connection_id: str, actor: str) -> dict[str, Any]:
        actor = self._actor(actor)
        with self._db() as db:
            row = db.execute("SELECT * FROM finance_bank_connection WHERE connection_id=? AND owner=?", (text(connection_id, 100), actor)).fetchone()
        if not row: raise ValueError("bank connection not found")
        return dict(row)

    def map_remote_account(self, connection_id: str, remote_account_id: str, account_id: str, remote_iban: str, actor: str) -> dict[str, Any]:
        actor = self._actor(actor); connection = self.bank_connection(connection_id, actor)
        remote_account_id = text(remote_account_id, 200)
        if not remote_account_id: raise ValueError("remote account id is required")
        with self._db() as db:
            account = db.execute("SELECT account_id FROM finance_account WHERE account_id=? AND owner=?", (text(account_id, 100), actor)).fetchone()
            if not account: raise ValueError("account not found")
            row = {"connection_id": connection["connection_id"], "remote_account_id": remote_account_id,
                   "account_id": account_id, "remote_iban": normalize_iban(remote_iban)}
            db.execute("""INSERT INTO finance_bank_connection_account(connection_id,remote_account_id,account_id,remote_iban)
                          VALUES(:connection_id,:remote_account_id,:account_id,:remote_iban)
                          ON CONFLICT(connection_id,remote_account_id) DO UPDATE SET account_id=excluded.account_id,remote_iban=excluded.remote_iban""", row)
            self._audit(db, actor, "bank_account_mapped", "bank_connection", connection_id, {"remote_account_id": remote_account_id, "account_id": account_id})
        return row

    def bank_account_mappings(self, connection_id: str, actor: str) -> list[dict[str, Any]]:
        connection = self.bank_connection(connection_id, actor)
        with self._db() as db:
            rows = db.execute("""SELECT m.*,a.name,a.institution,a.iban,a.currency FROM finance_bank_connection_account m
                                 JOIN finance_account a ON a.account_id=m.account_id WHERE m.connection_id=? ORDER BY a.name COLLATE NOCASE""", (connection["connection_id"],)).fetchall()
        return [dict(row) for row in rows]

    def set_tax_year_status(self, tax_year: int, status: str, actor: str, *, submitted_on: str = "", advisor_note: str = "") -> dict[str, Any]:
        actor = self._actor(actor); tax_year = int(tax_year); status = text(status, 40).casefold()
        if not 1900 <= tax_year <= 2200: raise ValueError("tax year is outside the supported range")
        if status not in TAX_YEAR_STATUSES: raise ValueError("tax year status is invalid")
        submitted = iso_date(submitted_on, "submitted_on", allow_empty=True)
        if status in {"submitted", "assessment_received", "archived"} and not submitted:
            raise ValueError("submitted_on is required after submission")
        row = {"owner": actor, "tax_year": tax_year, "status": status, "submitted_on": submitted,
               "advisor_note": text(advisor_note, 1000), "updated_at": _now()}
        with self._db() as db:
            db.execute("""INSERT INTO finance_tax_year(owner,tax_year,status,submitted_on,advisor_note,updated_at)
                          VALUES(:owner,:tax_year,:status,:submitted_on,:advisor_note,:updated_at)
                          ON CONFLICT(owner,tax_year) DO UPDATE SET status=excluded.status,submitted_on=excluded.submitted_on,advisor_note=excluded.advisor_note,updated_at=excluded.updated_at""", row)
            self._audit(db, actor, "tax_year_status_changed", "tax_year", str(tax_year), {"status": status})
        return row

    def audit(self, actor: str, *, limit: int = 200) -> list[dict[str, Any]]:
        actor, limit = self._actor(actor), max(1, min(int(limit), 1000))
        with self._db() as db: rows = db.execute("SELECT * FROM finance_audit WHERE actor=? ORDER BY audit_id DESC LIMIT ?", (actor, limit)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try: item["data"] = json.loads(item.pop("data_json"))
            except json.JSONDecodeError: item["data"] = {}
            result.append(item)
        return result

"""Validation helpers and SQLite schema for the shared finance core."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date
from typing import Any

ACCOUNT_KINDS = {"bank", "credit_card", "cash", "clearing", "internal"}
ENTRY_DIRECTIONS = {"income", "expense", "transfer", "internal"}
ENTRY_STATUSES = {"planned", "open", "partially_paid", "paid", "cancelled"}
SOURCE_TYPES = {"manual", "bank_transaction", "receipt", "invoice", "rental", "contract", "internal_allocation"}
ALLOCATION_TARGETS = {"person", "group", "cost_center", "project", "tag"}
OBLIGATION_KINDS = {"rent", "electricity", "gas", "insurance", "childcare", "subscription", "loan", "phone", "hosting", "other"}
RECURRENCE_UNITS = {"weekly", "monthly", "quarterly", "yearly"}
TAX_YEAR_STATUSES = {"collecting", "complete", "advisor", "submitted", "assessment_received", "archived"}
BANK_CONNECTION_STATUSES = {"configured", "authentication_required", "connected", "syncing", "error", "disabled"}
TAG_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,80}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_IBAN_RE = re.compile(r"^[A-Z]{2}[0-9A-Z]{13,32}$")
# ISO 13616 country lengths, SWIFT registry release 103 (September 2026).
# Source: https://www.moersbergerit.de/iban-formate/ (CC BY 4.0 table,
# derived from https://www.swift.com/de/node/301396).
# Unknown/new prefixes remain unknown for duplicate detection, not rejected
# from storage. This check is not proof of account existence or ownership.
_IBAN_LENGTHS = {
    code: length
    for length, countries in (
        (15, "NO"), (16, "BE"), (18, "DK FK FI FO GL NL SD"),
        (19, "MK SI"), (20, "AT BA EE KZ XK LT LU MN"),
        (21, "CH HR LV LI"), (22, "BH BG CR GE DE IE ME RS GB VA"),
        (23, "GI IQ IL OM SO TL AE"), (24, "AD VG MD PK RO SA SE SK ES CZ TN"),
        (25, "LY PT ST"), (26, "IS TR"), (27, "BI DJ FR GR IT MR MC SM"),
        (28, "AL AZ BY DO SV GT HN LB NI PL HU CY"), (29, "EG BR QA PS UA"),
        (30, "YE JO KW MU"), (31, "MT SC"), (32, "LC"), (33, "RU"),
    )
    for code in countries.split()
}

# National BBAN character classes from SWIFT IBAN Registry release 103.
# n = ASCII digit, a = ASCII letter, c = either. Adjacent equal classes
# are combined; no domestic account checksum or ownership check is implied.
# Cross-check: https://www.ibanwise.com/iban-countries/ (2026-12-09).
_BBAN_FORMATS = {
    code: re.compile(pattern)
    for pattern, countries in (
        (r"[0-9]{11}", "NO"), (r"[0-9]{12}", "BE"),
        (r"[0-9]{14}", "DK FI FO GL SD"), (r"[0-9]{15}", "SI"),
        (r"[0-9]{16}", "AT BA EE LT MN XK"), (r"[0-9]{17}", "HR"),
        (r"[0-9]{18}", "CR DE ME RS VA"), (r"[0-9]{19}", "AE IL SO TL"),
        (r"[0-9]{20}", "CZ ES SE SK TN"), (r"[0-9]{21}", "LY PT ST"),
        (r"[0-9]{22}", "IS"), (r"[0-9]{23}", "BI DJ MR"),
        (r"[0-9]{24}", "HU PL"), (r"[0-9]{25}", "EG"),
        (r"[A-Z]{2}[0-9]{12}", "FK"), (r"[A-Z]{2}[0-9]{16}", "GE"),
        (r"[A-Z]{4}[0-9]{10}", "NL"), (r"[A-Z]{4}[0-9]{14}", "GB IE"),
        (r"[A-Z]{4}[0-9]{15}", "IQ"), (r"[A-Z]{4}[0-9]{16}", "VG"),
        (r"[A-Z]{4}[0-9]{20}", "HN NI SV"),
        (r"[A-Z]{4}[0-9A-Z]{13}", "LV"), (r"[A-Z]{4}[0-9A-Z]{14}", "BH"),
        (r"[A-Z]{4}[0-9A-Z]{15}", "GI"), (r"[A-Z]{4}[0-9A-Z]{16}", "PK RO"),
        (r"[A-Z]{4}[0-9A-Z]{20}", "AZ"), (r"[A-Z]{4}[0-9A-Z]{21}", "PS QA"),
        (r"[A-Z]{4}[0-9A-Z]{22}", "KW"), (r"[A-Z]{4}[0-9A-Z]{24}", "LC"),
        (r"[A-Z]{4}[0-9]{6}[0-9A-Z]{8}", "BG"),
        (r"[A-Z]{4}[0-9]{4}[0-9A-Z]{18}", "JO YE"),
        (r"[A-Z]{4}[0-9]{5}[0-9A-Z]{18}", "MT"),
        (r"[A-Z]{4}[0-9]{19}[A-Z]{3}", "MU"), (r"[A-Z]{4}[0-9]{20}[A-Z]{3}", "SC"),
        (r"[A-Z]{1}[0-9]{10}[0-9A-Z]{12}", "IT SM"),
        (r"[0-9]{2}[0-9A-Z]{18}", "SA"),
        (r"[0-9]{3}[0-9A-Z]{13}", "KZ LU"), (r"[0-9]{3}[0-9A-Z]{16}", "OM"),
        (r"[0-9]{3}[0-9A-Z]{10}[0-9]{2}", "MK"),
        (r"[0-9]{4}[0-9A-Z]{20}", "LB"), (r"[0-9]{5}[0-9A-Z]{12}", "CH LI"),
        (r"[0-9]{6}[0-9A-Z]{16}", "TR"), (r"[0-9]{6}[0-9A-Z]{19}", "UA"),
        (r"[0-9]{7}[0-9A-Z]{16}", "GR"), (r"[0-9]{8}[0-9A-Z]{12}", "AD"),
        (r"[0-9]{8}[0-9A-Z]{16}", "AL CY"), (r"[0-9]{10}[0-9A-Z]{11}[0-9]{2}", "FR MC"),
        (r"[0-9]{14}[0-9A-Z]{15}", "RU"),
        (r"[0-9A-Z]{4}[0-9]{4}[0-9A-Z]{16}", "BY"),
        (r"[0-9A-Z]{4}[0-9]{20}", "DO"), (r"[0-9A-Z]{8}[0-9]{15}[0-9A-Z]{2}", "BR"),
        (r"[0-9A-Z]{20}", "MD"), (r"[0-9A-Z]{24}", "GT"),
    )
    for code in countries.split()
}


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").strip().split())[:limit]


def currency(value: Any) -> str:
    code = text(value or "EUR", 3).upper()
    if not _CURRENCY_RE.fullmatch(code):
        raise ValueError("currency must be a three-letter ISO code")
    return code


def iso_date(value: Any, field: str, *, allow_empty: bool = False) -> str:
    raw = text(value, 10)
    if not raw and allow_empty:
        return ""
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO date") from exc
    if not 1900 <= parsed.year <= 2200:
        raise ValueError(f"{field} is outside the supported range")
    return parsed.isoformat()


def positive_cents(value: Any, field: str = "amount") -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a number")
    try:
        cents = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be integer cents") from exc
    if cents <= 0 or cents > 99_999_999_999:
        raise ValueError(f"{field} is outside the supported range")
    return cents


def signed_cents(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("amount_cents must be a number")
    try:
        cents = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("amount_cents must be integer cents") from exc
    if cents == 0 or abs(cents) > 99_999_999_999:
        raise ValueError("amount_cents is outside the supported range")
    return cents


def normalize_iban(value: Any) -> str:
    iban = re.sub(r"\s+", "", str(value or "")).upper()
    if iban and not _IBAN_RE.fullmatch(iban):
        raise ValueError("IBAN is invalid")
    return iban


def iban_checksum_valid(iban: str) -> bool:
    """Check registered country length, BBAN structure and ISO 13616 mod-97."""
    if not _IBAN_RE.fullmatch(iban or ""):
        return False
    if _IBAN_LENGTHS.get(iban[:2]) != len(iban):
        return False
    bban_pattern = _BBAN_FORMATS.get(iban[:2])
    if bban_pattern is None or not bban_pattern.fullmatch(iban[4:]):
        return False
    if not re.fullmatch(r"[0-9]{2}", iban[2:4]) or not 2 <= int(iban[2:4]) <= 98:
        return False
    remainder = 0
    for character in iban[4:] + iban[:4]:
        expanded = str(ord(character) - 55) if character.isalpha() else character
        for digit in expanded:
            remainder = (remainder * 10 + int(digit)) % 97
    return remainder == 1


def known_sender_iban(value: Any) -> str:
    """Structurally and checksum-valid sender, else "" (unknown stays conservative)."""
    iban = re.sub(r"\s+", "", str(value or "")).upper()
    return iban if iban_checksum_valid(iban) else ""


CSV_SENDER_IBAN_HEADERS = ("auftraggeberiban", "zahlungspflichtigeriban", "absenderiban", "payeriban")
CSV_COUNTERPARTY_IBAN_HEADERS = ("gegenkontoiban", "counterpartyiban")
CSV_RECIPIENT_IBAN_HEADERS = ("empfaengeriban", "beguenstigteriban", "payeeiban")


def csv_header(value: str) -> str:
    value = value.strip().casefold()
    value = value.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    return re.sub(r"[^a-z0-9]+", "", value)


def bank_raw_json(value: Any) -> str:
    """Use the existing stored raw-data limit consistently in preview and commit."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))[:100000]


def confirmed_csv_counterparty_iban(values: dict[str, Any]) -> str:
    """Return a valid direction-specific IBAN only with consistent CSV evidence.

    The stored IBAN may be a generic raw value kept for legacy compatibility.
    Never promote it to a match signal without evidence in the original fields.
    """
    iban = known_sender_iban(values.get("counterparty_iban"))
    amount = int(values.get("amount_cents", 0))
    if not iban or not amount:
        return ""
    headers = (CSV_SENDER_IBAN_HEADERS if amount > 0 else CSV_RECIPIENT_IBAN_HEADERS)
    try:
        raw = values.get("raw")
        serialized = bank_raw_json(raw) if raw is not None else values.get("raw_json", "")
        raw = json.loads(serialized)
    except (ValueError, TypeError, RecursionError):
        return ""
    if not isinstance(raw, dict):
        return ""
    claims = [
        known_sender_iban(value)
        for key, value in raw.items()
        if isinstance(key, str)
        and csv_header(key) in headers + CSV_COUNTERPARTY_IBAN_HEADERS
        and str(value or "").strip()
    ]
    return iban if claims and all(claim == iban for claim in claims) else ""


def incoming_duplicate_sender(values: dict[str, Any]) -> str:
    """Known sender for a credit; outgoing or unknown keep heuristic behavior.

    A checksum-invalid or malformed sender is unknown, never a distinct
    identity that could suppress a duplicate warning.
    """
    if int(values.get("amount_cents", 0)) <= 0:
        return ""
    # A missing or cross-account batch cannot establish the source format.
    # Batchless manual/FinTS rows retain their existing semantics.
    if values.get("import_batch_id") and not values.get("source_type"):
        return ""
    sender = known_sender_iban(values.get("counterparty_iban"))
    if sender and values.get("source_type") == "csv":
        return confirmed_csv_counterparty_iban(values)
    return sender


def transaction_fingerprint(values: dict[str, Any]) -> str:
    """Heuristic fingerprint. It must never be used as a hard uniqueness key."""
    payload = {
        "account_id": str(values.get("account_id", "")),
        "booking_date": str(values.get("booking_date", "")),
        "value_date": str(values.get("value_date", "")),
        "amount_cents": int(values.get("amount_cents", 0)),
        "currency": str(values.get("currency", "EUR")).upper(),
        "counterparty_iban": re.sub(r"\s+", "", str(values.get("counterparty_iban", ""))).upper(),
        "counterparty_name": text(values.get("counterparty_name", ""), 300).casefold(),
        "purpose": text(values.get("purpose", ""), 2000).casefold(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


SCHEMA = """
CREATE TABLE IF NOT EXISTS finance_account(
    account_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL,
    institution TEXT NOT NULL DEFAULT '', iban TEXT NOT NULL DEFAULT '',
    bic TEXT NOT NULL DEFAULT '', currency TEXT NOT NULL DEFAULT 'EUR',
    owner TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS finance_account_owner_iban_uq
    ON finance_account(owner, iban) WHERE iban <> '';
CREATE TABLE IF NOT EXISTS finance_import_batch(
    batch_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, source_type TEXT NOT NULL,
    source_name TEXT NOT NULL DEFAULT '', file_sha256 TEXT NOT NULL DEFAULT '',
    period_start TEXT NOT NULL DEFAULT '', period_end TEXT NOT NULL DEFAULT '',
    statement_index INTEGER NOT NULL DEFAULT -1 CHECK(statement_index >= -1),
    imported_by TEXT NOT NULL, imported_at INTEGER NOT NULL,
    row_count INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'imported',
    FOREIGN KEY(account_id) REFERENCES finance_account(account_id)
);
CREATE TABLE IF NOT EXISTS finance_bank_transaction(
    transaction_id TEXT PRIMARY KEY, account_id TEXT NOT NULL,
    import_batch_id TEXT NOT NULL DEFAULT '', booking_date TEXT NOT NULL,
    value_date TEXT NOT NULL DEFAULT '', amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR', counterparty_name TEXT NOT NULL DEFAULT '',
    counterparty_iban TEXT NOT NULL DEFAULT '', purpose TEXT NOT NULL DEFAULT '',
    bank_transaction_id TEXT NOT NULL DEFAULT '', end_to_end_id TEXT NOT NULL DEFAULT '',
    mandate_id TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL,
    duplicate_state TEXT NOT NULL DEFAULT 'distinct', raw_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL, FOREIGN KEY(account_id) REFERENCES finance_account(account_id)
);
CREATE INDEX IF NOT EXISTS finance_tx_account_date_idx
    ON finance_bank_transaction(account_id, booking_date, transaction_id);
CREATE INDEX IF NOT EXISTS finance_tx_fingerprint_idx
    ON finance_bank_transaction(account_id, fingerprint);
CREATE INDEX IF NOT EXISTS finance_tx_bank_id_idx
    ON finance_bank_transaction(account_id, bank_transaction_id);
CREATE TABLE IF NOT EXISTS finance_entry(
    entry_id TEXT PRIMARY KEY, owner TEXT NOT NULL, account_id TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL, amount_cents INTEGER NOT NULL, currency TEXT NOT NULL DEFAULT 'EUR',
    booking_date TEXT NOT NULL, value_date TEXT NOT NULL DEFAULT '', description TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT '', source_type TEXT NOT NULL DEFAULT 'manual',
    source_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'paid', tax_year INTEGER,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS finance_entry_owner_date_idx
    ON finance_entry(owner, booking_date, entry_id);
CREATE UNIQUE INDEX IF NOT EXISTS finance_entry_source_uq
    ON finance_entry(owner, source_type, source_id)
    WHERE source_type <> 'manual' AND source_id <> '';
CREATE TABLE IF NOT EXISTS finance_tag(
    tag_id TEXT PRIMARY KEY, owner TEXT NOT NULL, label TEXT NOT NULL COLLATE NOCASE,
    created_at INTEGER NOT NULL, UNIQUE(owner, label)
);
CREATE TABLE IF NOT EXISTS finance_entry_tag(
    entry_id TEXT NOT NULL, tag_id TEXT NOT NULL, PRIMARY KEY(entry_id, tag_id),
    FOREIGN KEY(entry_id) REFERENCES finance_entry(entry_id) ON DELETE CASCADE,
    FOREIGN KEY(tag_id) REFERENCES finance_tag(tag_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS finance_allocation(
    allocation_id TEXT PRIMARY KEY, entry_id TEXT NOT NULL, target_type TEXT NOT NULL,
    target_id TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', amount_cents INTEGER,
    share_basis_points INTEGER, created_at INTEGER NOT NULL,
    FOREIGN KEY(entry_id) REFERENCES finance_entry(entry_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS finance_allocation_entry_idx
    ON finance_allocation(entry_id, allocation_id);
CREATE TABLE IF NOT EXISTS finance_audit(
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, event TEXT NOT NULL,
    entity_type TEXT NOT NULL, entity_id TEXT NOT NULL, data_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS finance_audit_entity_idx
    ON finance_audit(entity_type, entity_id, audit_id);
CREATE TABLE IF NOT EXISTS finance_obligation(
    obligation_id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
    kind TEXT NOT NULL, direction TEXT NOT NULL, amount_cents INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR', recurrence_unit TEXT NOT NULL,
    interval_count INTEGER NOT NULL DEFAULT 1, due_day INTEGER,
    starts_on TEXT NOT NULL, ends_on TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '', counterparty_name TEXT NOT NULL DEFAULT '',
    counterparty_iban TEXT NOT NULL DEFAULT '', reference TEXT NOT NULL DEFAULT '',
    contract_document_id TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS finance_obligation_owner_idx
    ON finance_obligation(owner, active, kind, obligation_id);
CREATE TABLE IF NOT EXISTS finance_transaction_match(
    match_id TEXT PRIMARY KEY, owner TEXT NOT NULL, transaction_id TEXT NOT NULL,
    source_type TEXT NOT NULL, source_id TEXT NOT NULL, score INTEGER NOT NULL DEFAULT 0,
    allocated_cents INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'confirmed', note TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    UNIQUE(owner, transaction_id, source_type, source_id),
    FOREIGN KEY(transaction_id) REFERENCES finance_bank_transaction(transaction_id)
);
CREATE INDEX IF NOT EXISTS finance_match_tx_idx
    ON finance_transaction_match(transaction_id, state);
CREATE TABLE IF NOT EXISTS finance_bank_connection(
    connection_id TEXT PRIMARY KEY, owner TEXT NOT NULL, provider TEXT NOT NULL,
    institution TEXT NOT NULL DEFAULT '', bank_code TEXT NOT NULL DEFAULT '',
    endpoint TEXT NOT NULL DEFAULT '', login_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'configured', last_successful_sync INTEGER,
    last_error TEXT NOT NULL DEFAULT '', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
    UNIQUE(owner, provider, institution, login_id)
);
CREATE TABLE IF NOT EXISTS finance_bank_connection_account(
    connection_id TEXT NOT NULL, remote_account_id TEXT NOT NULL,
    account_id TEXT NOT NULL, remote_iban TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(connection_id, remote_account_id),
    FOREIGN KEY(connection_id) REFERENCES finance_bank_connection(connection_id) ON DELETE CASCADE,
    FOREIGN KEY(account_id) REFERENCES finance_account(account_id)
);
CREATE TABLE IF NOT EXISTS finance_fints_challenge(
    token_hash TEXT PRIMARY KEY, owner TEXT NOT NULL, connection_id TEXT NOT NULL,
    operation TEXT NOT NULL DEFAULT 'balance', payload TEXT NOT NULL,
    created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL,
    FOREIGN KEY(connection_id) REFERENCES finance_bank_connection(connection_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS finance_fints_challenge_owner_expiry_idx
    ON finance_fints_challenge(owner, expires_at);
CREATE TABLE IF NOT EXISTS finance_tax_year(
    owner TEXT NOT NULL, tax_year INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'collecting',
    submitted_on TEXT NOT NULL DEFAULT '', advisor_note TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL, PRIMARY KEY(owner, tax_year)
);
CREATE TABLE IF NOT EXISTS finance_tax_reference(
    reference_id TEXT PRIMARY KEY, owner TEXT NOT NULL, tax_year INTEGER NOT NULL,
    category TEXT NOT NULL, source_type TEXT NOT NULL, source_id TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '', evidence_type TEXT NOT NULL DEFAULT '',
    carry_forward INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL,
    UNIQUE(owner, tax_year, source_type, source_id)
);
CREATE INDEX IF NOT EXISTS finance_tax_reference_year_idx
    ON finance_tax_reference(owner, tax_year, category);
"""

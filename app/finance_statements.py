"""Bank statement parsing and idempotent import for the shared finance core.

Supported input formats:
- CSV exports with common German/English banking column names
- ISO 20022 CAMT.052/CAMT.053 XML
- MT940 statements

Parsing never mutates finance data. ``FinanceStatementImporter.commit`` is the
only write path and reuses ``FinanceStore`` source/idempotency rules.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable

from defusedxml import ElementTree as ET

from .finance_schema import (
    CSV_COUNTERPARTY_IBAN_HEADERS, CSV_RECIPIENT_IBAN_HEADERS, CSV_SENDER_IBAN_HEADERS,
    confirmed_csv_counterparty_iban, csv_header as _header, currency, iso_date,
    known_sender_iban, normalize_iban, text, transaction_fingerprint,
)
from .finance_store import FinanceStore, LegacyStatementAmbiguous
from .settings_store import MAX_FINANCE_IMPORT_LIMIT_BYTES

_MAX_STATEMENT_BYTES = MAX_FINANCE_IMPORT_LIMIT_BYTES
_MAX_ROWS = 100_000
_MONEY = Decimal("0.01")


@dataclass(slots=True)
class ParsedStatement:
    format: str
    account_iban: str = ""
    account_reference: str = ""
    currency: str = "EUR"
    period_start: str = ""
    period_end: str = ""
    statement_id: str = ""
    transactions: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "account_iban": self.account_iban,
            "account_reference": self.account_reference,
            "currency": self.currency,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "statement_id": self.statement_id,
            "transactions": [dict(row) for row in self.transactions],
        }


def _checked_bytes(data: bytes | bytearray | memoryview) -> bytes:
    raw = bytes(data)
    if not raw:
        raise ValueError("Kontoauszug ist leer")
    if len(raw) > _MAX_STATEMENT_BYTES:
        raise ValueError("Kontoauszug ist zu groß")
    return raw


def _decode_text(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise ValueError("Zeichensatz des Kontoauszugs wird nicht unterstützt")


def _amount_cents(value: Any) -> int:
    raw = str(value or "").strip().replace("\u00a0", "").replace(" ", "")
    if not raw:
        raise ValueError("Betrag fehlt")
    raw = re.sub(r"[^0-9,.-]", "", raw)
    if raw.count(",") and raw.count("."):
        if raw.rfind(",") > raw.rfind("."):
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        amount = Decimal(raw).quantize(_MONEY, rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("Betrag ist ungültig") from exc
    cents = int(amount * 100)
    if cents == 0 or abs(cents) > 99_999_999_999:
        raise ValueError("Betrag ist außerhalb des unterstützten Bereichs")
    return cents


def _csv_amount_cents(value: Any) -> int:
    raw = str(value or "").strip()
    # Never strip unknown characters or malformed grouping into a different amount.
    if not re.fullmatch(
        r"[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+"
        r"|[0-9]{1,3}(?:\.[0-9]{3})+,[0-9]+"
        r"|[0-9]{1,3}(?:,[0-9]{3})+\.[0-9]+"
        r"|[0-9]{1,3}(?:[ \u00a0][0-9]{3})+(?:[.,][0-9]+)?)",
        raw,
    ):
        raise ValueError("CSV-Betrag ist ungültig")
    return _amount_cents(raw)


def _date_value(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    raw = raw.split("T", 1)[0]
    for pattern in (r"(\d{4})-(\d{2})-(\d{2})", r"(\d{2})\.(\d{2})\.(\d{4})", r"(\d{2})/(\d{2})/(\d{4})"):
        match = re.fullmatch(pattern, raw)
        if not match:
            continue
        parts = match.groups()
        if pattern.startswith(r"(\d{4})"):
            year, month, day = map(int, parts)
        else:
            day, month, year = map(int, parts)
        try:
            return iso_date(date(year, month, day).isoformat(), "statement date")
        except ValueError as exc:
            raise ValueError(f"Ungültiges Datum: {raw}") from exc
    raise ValueError(f"Nicht unterstütztes Datum: {raw}")


_CSV_ALIASES: dict[str, tuple[str, ...]] = {
    "booking_date": ("buchungstag", "buchungsdatum", "bookingdate", "date"),
    "value_date": ("valuta", "valutadatum", "wertstellung", "valuedate"),
    "amount": ("betrag", "amount", "umsatz", "transactionamount"),
    "currency": ("waehrung", "currency", "currencycode"),
    "counterparty_name": ("auftraggeberempfaenger", "empfaengerzahlungspflichtiger", "gegenpartei", "name"),
    "sender_name": ("auftraggeber", "zahlungspflichtiger", "absender", "payer"),
    "recipient_name": ("empfaenger", "beguenstigter", "payee"),
    "counterparty_iban": CSV_COUNTERPARTY_IBAN_HEADERS,
    "sender_iban": CSV_SENDER_IBAN_HEADERS,
    "recipient_iban": CSV_RECIPIENT_IBAN_HEADERS,
    "generic_iban": ("iban",),
    "purpose": ("verwendungszweck", "buchungstext", "beschreibung", "purpose", "memo", "description"),
    "bank_transaction_id": ("transaktionsid", "transactionid", "banktransactionid", "umsatzid"),
    "end_to_end_id": ("endtoendreferenz", "endtoendid", "endtoendreference"),
    "mandate_id": ("mandatsreferenz", "mandateid", "mandatereference"),
}


def _csv_column_map(fieldnames: Iterable[str]) -> dict[str, str]:
    names = [name for name in fieldnames if name is not None]
    if len(set(names)) != len(names):
        raise ValueError("CSV enthält mehrdeutige Spaltenüberschriften")
    normalized = [(_header(name), name) for name in names]
    result: dict[str, str] = {}
    for target, aliases in _CSV_ALIASES.items():
        matches = [name for key, name in normalized if key in aliases]
        # Names and purposes may legitimately have multiple descriptive columns.
        if len(matches) > 1 and target not in {"counterparty_name", "sender_name", "recipient_name", "purpose"}:
            raise ValueError("CSV enthält mehrdeutige Spaltenüberschriften")
        for alias in aliases:
            matching = [name for key, name in normalized if key == alias]
            if matching:
                result[target] = matching[-1]
                break
    if "booking_date" not in result or "amount" not in result:
        raise ValueError("CSV benötigt mindestens Buchungstag und Betrag")
    return result


def _csv_preamble_and_body(text_value: str) -> tuple[list[str], str]:
    # Only CR/LF delimit physical CSV lines; preserve the original body verbatim.
    lines = io.StringIO(text_value, newline="").readlines()
    for index, line in enumerate(lines[:50]):
        if not line.strip():
            continue
        for delimiter in (";", ",", "\t"):
            cells = [_header(cell) for cell in line.split(delimiter)]
            if any(cell in _CSV_ALIASES["booking_date"] for cell in cells) and any(cell in _CSV_ALIASES["amount"] for cell in cells):
                return [item.rstrip("\r\n") for item in lines[:index]], "".join(lines[index:])
    return [], text_value


def _preamble_iban(line: str) -> str:
    """Extract an IBAN from a CSV preamble without a backtracking capture."""
    marker = re.search(r"\bIBAN\b", line, re.IGNORECASE)
    if marker is None:
        return ""
    cursor = marker.end()
    while cursor < len(line) and line[cursor].isspace():
        cursor += 1
    if cursor < len(line) and line[cursor] in {":", ";", "="}:
        cursor += 1
    while cursor < len(line) and line[cursor].isspace():
        cursor += 1

    if cursor + 2 > len(line) or not all(
        character.isascii() and character.isalpha()
        for character in line[cursor:cursor + 2]
    ):
        return ""
    candidate = [line[cursor], line[cursor + 1]]
    cursor += 2
    alphanumeric_count = 2
    while cursor < len(line) and alphanumeric_count < 34:
        character = line[cursor]
        if not (character.isspace() or character.isascii() and character.isalnum()):
            break
        if not character.isspace():
            alphanumeric_count += 1
        candidate.append(character)
        cursor += 1
    if alphanumeric_count < 15:
        return ""
    return "".join(candidate)


def _csv_counterparty(source, columns, amount, account_iban):
    party = "sender" if amount > 0 else "recipient"
    name = next((source.get(columns.get(key, ""), "") for key in (f"{party}_name", "counterparty_name")
                 if text(source.get(columns.get(key, ""), ""), 300)), "")
    field = columns.get(f"{party}_iban") or columns.get("counterparty_iban")
    # A blank directional cell is not a claim; an explicit counterparty
    # cell can supply it. Never fall back from a nonempty malformed claim.
    if field and not str(source.get(field, "") or "").strip():
        field = columns.get("counterparty_iban") or field
    generic = not field and not ({"sender_iban", "recipient_iban", "counterparty_iban"} & columns.keys())
    if generic:
        field = columns.get("generic_iban")
    try:
        iban = normalize_iban(source.get(field, "") if field else "")
    except ValueError:
        iban = ""
    if generic and iban == account_iban:
        iban = ""
    return text(name, 300), iban


def parse_csv(raw: bytes) -> list[ParsedStatement]:
    try:
        return _parse_csv(raw)
    except csv.Error as exc:
        raise ValueError("CSV-Format ist ungültig") from exc


def _parse_csv(raw: bytes) -> list[ParsedStatement]:
    text_value = _decode_text(raw)
    preamble, body = _csv_preamble_and_body(text_value)
    # Sniffer expects LF-separated lines; normalize only its sample, not the data.
    sample = body[:8192].replace("\r\n", "\n").replace("\r", "\n")
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t,")
    except csv.Error:
        class Semi(csv.excel):
            delimiter = ";"
        dialect = Semi
    reader = csv.DictReader(io.StringIO(body, newline=""), dialect=dialect, strict=True)
    if not reader.fieldnames:
        raise ValueError("CSV enthält keine Kopfzeile")
    columns = _csv_column_map(reader.fieldnames)
    account_iban = ""
    account_reference = ""
    for line in preamble:
        candidate_iban = _preamble_iban(line)
        if candidate_iban:
            try:
                candidate_iban = normalize_iban(candidate_iban)
            except ValueError:
                candidate_iban = ""
            if candidate_iban:
                if account_iban and account_iban != candidate_iban:
                    raise ValueError("CSV enthaelt widerspruechliche Konto-IBANs")
                account_iban = candidate_iban
        if not account_reference and re.search(r"konto|account", line, re.IGNORECASE):
            account_reference = text(line.split(":", 1)[-1], 100)
    rows: list[dict[str, Any]] = []
    dates: list[str] = []
    detected_currency = "EUR"
    for number, source in enumerate(reader, start=2):
        if len(rows) >= _MAX_ROWS:
            raise ValueError("CSV enthält zu viele Buchungen")
        if not any(str(value or "").strip() for value in source.values()):
            continue
        if None in source or any(value is None for value in source.values()):
            raise ValueError(f"CSV-Zeile {number} hat eine abweichende Spaltenanzahl")
        booking_date = _date_value(source.get(columns["booking_date"], ""))
        if not booking_date:
            raise ValueError(f"CSV-Zeile {number} ohne Buchungsdatum")
        value_date = _date_value(source.get(columns.get("value_date", ""), "")) if columns.get("value_date") and source.get(columns["value_date"], "") else ""
        amount = _csv_amount_cents(source.get(columns["amount"], ""))
        row_currency = (source.get(columns.get("currency", ""), "") or detected_currency).strip()
        if not re.fullmatch(r"[A-Za-z]{3}", row_currency):
            raise ValueError(f"CSV-Zeile {number} mit ungültiger Währung")
        row_currency = row_currency.upper()
        detected_currency = row_currency
        counterparty_name, counterparty_iban = _csv_counterparty(source, columns, amount, account_iban)
        rows.append({
            "booking_date": booking_date,
            "value_date": value_date,
            "amount_cents": amount,
            "currency": row_currency,
            "counterparty_name": counterparty_name,
            "counterparty_iban": counterparty_iban,
            "purpose": text(source.get(columns.get("purpose", ""), ""), 2000),
            "bank_transaction_id": text(source.get(columns.get("bank_transaction_id", ""), ""), 300),
            "end_to_end_id": text(source.get(columns.get("end_to_end_id", ""), ""), 300),
            "mandate_id": text(source.get(columns.get("mandate_id", ""), ""), 300),
            "raw": {str(key): str(value or "") for key, value in source.items() if key is not None},
            "source_row": number,
        })
        dates.append(booking_date)
    if not rows:
        raise ValueError("CSV enthält keine Buchungen")
    return [ParsedStatement(
        format="csv", account_iban=account_iban, account_reference=account_reference,
        currency=detected_currency, period_start=min(dates), period_end=max(dates),
        transactions=rows,
    )]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(node: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in node.iter() if _local(child.tag) == name]


def _first_text(node: ET.Element | None, *path: str) -> str:
    if node is None:
        return ""
    current: ET.Element | None = node
    for name in path:
        current = next((child for child in list(current) if _local(child.tag) == name), None)
        if current is None:
            return ""
    return text(current.text, 2000)


def _desc_text(node: ET.Element | None, name: str) -> str:
    if node is None:
        return ""
    found = next((child for child in node.iter() if _local(child.tag) == name and text(child.text, 2000)), None)
    return text(found.text, 2000) if found is not None else ""


def _camt_date(node: ET.Element, container: str) -> str:
    parents = [child for child in node if _local(child.tag) == container]
    if not parents:
        return ""
    if len(parents) != 1 or len(parents[0]) != 1:
        raise ValueError("CAMT-Buchung ohne eindeutiges Datum")
    value = parents[0][0]
    if (_local(value.tag) not in {"Dt", "DtTm"} or len(value)
            or not (value.text or "").strip() or (parents[0].text or "").strip()
            or (value.tail or "").strip()):
        raise ValueError("CAMT-Buchung ohne eindeutiges Datum")
    return _date_value(text(value.text, 2000))


def _camt_party(tx: ET.Element | None, credit: bool) -> tuple[str, str]:
    if tx is None:
        return "", ""
    # For incoming credits the counterparty is the debtor, for outgoing debits the creditor.
    party_name = "Dbtr" if credit else "Cdtr"
    account_name = "DbtrAcct" if credit else "CdtrAcct"
    related = [child for child in tx if _local(child.tag) == "RltdPties"]
    if len(related) != 1:
        return "", ""
    parties = [child for child in related[0] if _local(child.tag) == party_name]
    accounts = [child for child in related[0] if _local(child.tag) == account_name]
    name = text(_desc_text(parties[0], "Nm"), 300) if len(parties) == 1 else ""
    if len(accounts) != 1:
        return name, ""
    try:
        iban, _ = _camt_account_identity(accounts[0])
    except ValueError:
        # An uncertain optional counterparty must not suppress a duplicate warning.
        iban = ""
    return name, iban


def _camt_currency(value: str) -> str:
    code = value.strip()
    if not re.fullmatch(r"[A-Za-z]{3}", code):
        raise ValueError("CAMT-Buchung mit ungueltiger Waehrung")
    return code.upper()


def _camt_account_currency(account: ET.Element | None) -> str:
    nodes = [child for child in account if _local(child.tag) == "Ccy"] if account is not None else []
    if not nodes:
        return "EUR"
    if len(nodes) != 1 or len(nodes[0]):
        raise ValueError("CAMT-Konto ohne eindeutige Waehrung")
    return _camt_currency(nodes[0].text or "")


def _camt_account_identity(account: ET.Element | None) -> tuple[str, str]:
    ids = [child for child in account if _local(child.tag) == "Id"] if account is not None else []
    if not ids:
        return "", ""
    if len(ids) != 1 or len(ids[0]) > 1:
        raise ValueError("CAMT-Konto ohne eindeutige Identifikation")
    identity = ids[0]
    if not len(identity):
        # Legacy plain account references still require explicit account selection.
        return "", text(identity.text, 100)
    choice = identity[0]
    if (identity.text or "").strip() or (choice.tail or "").strip():
        raise ValueError("CAMT-Konto ohne eindeutige Identifikation")
    if _local(choice.tag) == "Othr":
        return "", _first_text(choice, "Id") or text(choice.text, 100)
    if _local(choice.tag) != "IBAN" or len(choice):
        raise ValueError("CAMT-Konto ohne eindeutige Identifikation")
    try:
        iban = normalize_iban(choice.text)
    except ValueError as exc:
        raise ValueError("CAMT-Konto mit ungueltiger IBAN") from exc
    if not iban:
        raise ValueError("CAMT-Konto mit ungueltiger IBAN")
    return iban, ""


def parse_camt(raw: bytes) -> list[ParsedStatement]:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError("CAMT XML ist ungültig") from exc
    containers = [node for node in root.iter() if _local(node.tag) in {"Stmt", "Rpt"}]
    if not containers:
        raise ValueError("Kein CAMT.052/053-Kontoauszug gefunden")
    statements: list[ParsedStatement] = []
    for container in containers:
        accounts = [child for child in container if _local(child.tag) == "Acct"]
        if len(accounts) > 1:
            raise ValueError("CAMT-Konto ohne eindeutige Identifikation")
        account = accounts[0] if accounts else None
        iban, account_ref = _camt_account_identity(account)
        statement_id = _first_text(container, "Id")
        rows: list[dict[str, Any]] = []
        dates: list[str] = []
        statement_currency = _camt_account_currency(account)
        for entry in [node for node in list(container) if _local(node.tag) == "Ntry"]:
            amount_nodes = [child for child in entry if _local(child.tag) == "Amt"]
            if len(amount_nodes) != 1 or len(amount_nodes[0]):
                raise ValueError("CAMT-Buchung ohne eindeutigen Betrag")
            amount_node = amount_nodes[0]
            amount_text = (amount_node.text or "").strip()
            # XML decimal amounts are unsigned here; CdtDbtInd supplies the direction.
            if len(amount_text) > 100 or not re.fullmatch(r"\+?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", amount_text):
                raise ValueError("CAMT-Buchung mit ungueltigem Betrag")
            cents = _amount_cents(amount_text)
            indicator_nodes = [child for child in entry if _local(child.tag) == "CdtDbtInd"]
            if len(indicator_nodes) != 1 or len(indicator_nodes[0]):
                raise ValueError("CAMT-Buchung ohne eindeutige Soll-/Haben-Kennzeichnung")
            indicator = text(indicator_nodes[0].text, 2000).upper()
            if indicator not in {"CRDT", "DBIT"}:
                raise ValueError("CAMT-Buchung ohne gueltige Soll-/Haben-Kennzeichnung")
            credit = indicator == "CRDT"
            if not credit:
                cents = -abs(cents)
            else:
                cents = abs(cents)
            row_currency = _camt_currency(amount_node.attrib.get("Ccy", statement_currency))
            booking_date = _camt_date(entry, "BookgDt") or _camt_date(entry, "ValDt")
            value_date = _camt_date(entry, "ValDt")
            if not booking_date:
                raise ValueError("CAMT-Buchung ohne Buchungsdatum")
            details = (node for node in entry.iter() if _local(node.tag) == "TxDtls")
            tx = next(details, None)
            aggregate = next(details, None) is not None
            # The entry amount is a total; no single component identifies its party or references.
            if aggregate:
                tx = None
            counterparty_name, counterparty_iban = _camt_party(tx, credit)
            refs = next((node for node in tx.iter() if _local(node.tag) == "Refs"), None) if tx is not None else None
            remittance = next((node for node in tx.iter() if _local(node.tag) == "RmtInf"), None) if tx is not None else None
            purpose_parts = [text(node.text, 1000) for node in remittance.iter() if _local(node.tag) in {"Ustrd", "AddtlRmtInf"} and text(node.text, 1000)] if remittance is not None else []
            bank_id = _desc_text(refs, "AcctSvcrRef") or _first_text(entry, "AcctSvcrRef") or _first_text(entry, "NtryRef")
            rows.append({
                "booking_date": booking_date,
                "value_date": value_date,
                "amount_cents": cents,
                "currency": row_currency,
                "counterparty_name": counterparty_name,
                "counterparty_iban": counterparty_iban,
                "purpose": text(" ".join(purpose_parts) or _first_text(entry, "AddtlNtryInf"), 2000),
                "bank_transaction_id": text(bank_id, 300),
                "end_to_end_id": text(_desc_text(refs, "EndToEndId"), 300),
                "mandate_id": text(_desc_text(refs, "MndtId"), 300),
                "raw": {"camt_entry_reference": _first_text(entry, "NtryRef"), "credit_debit": indicator,
                        **({"camt_aggregate": True} if aggregate else {})},
            })
            dates.append(booking_date)
        if rows:
            statements.append(ParsedStatement(
                format="camt", account_iban=iban, account_reference=text(account_ref, 100),
                currency=statement_currency, period_start=min(dates), period_end=max(dates),
                statement_id=text(statement_id, 200), transactions=rows,
            ))
    if not statements:
        raise ValueError("CAMT-Datei enthält keine Buchungen")
    return statements


def _mt940_date(value: str) -> str:
    if re.fullmatch(r"\d{6}", value):
        year = 2000 + int(value[:2]) if int(value[:2]) < 70 else 1900 + int(value[:2])
        return date(year, int(value[2:4]), int(value[4:6])).isoformat()
    raise ValueError("Ungültiges MT940-Datum")


def _mt940_booking_date(entry: str | None, value_date: str) -> str:
    # Field 61 supplies the value date with year, but only MMDD for booking.
    if not entry:
        return value_date
    effective = date.fromisoformat(value_date)
    candidates = []
    for year in (effective.year, effective.year - 1, effective.year + 1):
        try:
            candidate = date(year, int(entry[:2]), int(entry[2:]))
        except ValueError:
            continue
        if abs((candidate - effective).days) <= 183:
            candidates.append(candidate)
    if not candidates:
        raise ValueError("Ungültiges MT940-Buchungsdatum")
    return min(candidates, key=lambda candidate: abs((candidate - effective).days)).isoformat()


def _mt940_purpose(raw: str) -> tuple[str, str, str]:
    fields: dict[str, list[str]] = {}
    current = "20"
    parts = re.split(r"\?(\d{2})", raw)
    for part in parts:
        if re.fullmatch(r"\d{2}", part):
            current = part
        elif part:
            fields.setdefault(current, []).append(part.strip())
    name = " ".join(fields.get("32", []) + fields.get("33", []))
    # Only the structured ?31 counterparty account proves the sender. An
    # IBAN in free-text purpose subfields (?20-?29) can name anyone, so it
    # must not become a known identity that suppresses a duplicate warning;
    # it stays visible in purpose/raw. Ambiguous or checksum-invalid ?31
    # values likewise stay unknown.
    # Validate each complete occurrence, including empty or malformed ones.
    # Dropping an invalid occurrence would make a conflicting field look known.
    ibans = {known_sender_iban(value.strip().removeprefix(":"))
             for field, value in zip(parts[1::2], parts[2::2]) if field == "31"}
    iban = next(iter(ibans)) if len(ibans) == 1 else ""
    purpose = " ".join(fields.get("20", []) + fields.get("21", []) + fields.get("22", []) + fields.get("23", []) + fields.get("24", []) + fields.get("25", []) + fields.get("26", []) + fields.get("27", []) + fields.get("28", []) + fields.get("29", []))
    return text(name, 300), iban, text(purpose or raw, 2000)


def _mt940_statement_currency(tags: list[re.Match[str]]) -> str:
    codes: set[str] = set()
    for tag in tags:
        if tag.group(1) not in {"60F", "60M", "62F", "62M"}:
            continue
        match = re.match(r"^[CD][0-9]{6}([A-Z]{3})[0-9]", tag.group(2).strip())
        if not match:
            raise ValueError("Ungültige MT940-Saldowährung")
        codes.add(match.group(1))
    if len(codes) > 1:
        raise ValueError("Widersprüchliche MT940-Saldowährungen")
    # Retain the existing default for abbreviated exports without balance tags.
    return next(iter(codes), "EUR")


def parse_mt940(raw: bytes) -> list[ParsedStatement]:
    value = _decode_text(raw).replace("\r\n", "\n")
    blocks = re.split(r"(?=^:20:)", value, flags=re.MULTILINE)
    statements: list[ParsedStatement] = []
    for block in blocks:
        if ":61:" not in block:
            continue
        account_ref_match = re.search(r"^:25:(.+)$", block, re.MULTILINE)
        statement_match = re.search(r"^:28C?:(.+)$", block, re.MULTILINE)
        account_ref = text(account_ref_match.group(1) if account_ref_match else "", 100)
        iban = ""
        try:
            compact = re.sub(r"[^0-9A-Z]", "", account_ref.upper())
            if compact.startswith(tuple(f"{a}{b}" for a in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" for b in "ABCDEFGHIJKLMNOPQRSTUVWXYZ")):
                iban = normalize_iban(compact)
        except ValueError:
            iban = ""
        tags = list(re.finditer(r"^:(\d{2}[A-Z]?):(.*?)(?=^:\d{2}[A-Z]?:|\Z)", block, re.MULTILINE | re.DOTALL))
        statement_currency = _mt940_statement_currency(tags)
        rows: list[dict[str, Any]] = []
        dates: list[str] = []
        index = 0
        while index < len(tags):
            tag, payload = tags[index].group(1), tags[index].group(2).strip()
            if tag != "61":
                index += 1
                continue
            match = re.match(r"(?P<date>\d{6})(?P<value>\d{4})?(?P<mark>[R]?[DC])(?P<funds>[A-Z])?(?P<amount>[0-9,]+)(?P<rest>.*)", payload, re.DOTALL)
            if not match:
                raise ValueError("Nicht unterstützte MT940-:61:-Buchung")
            value_date = _mt940_date(match.group("date"))
            booking_date = _mt940_booking_date(match.group("value"), value_date)
            # Do not let a malformed decimal suffix become part of the reference.
            # The type code marks the end of the booked amount in field 61.
            amount = match.group("amount")
            if (not re.fullmatch(r"[0-9]+(?:,[0-9]*)?", amount)
                    or not re.match(r"[NFS][A-Z0-9]{3}", match.group("rest"))):
                raise ValueError("Ungültiger MT940-:61:-Betrag oder Buchungsschlüssel")
            cents = abs(_amount_cents(match.group("amount")))
            if match.group("mark") in {"D", "RC"}:
                cents = -cents
            rest = text(match.group("rest"), 2000)
            # Field 61 supplementary details start on a separate line.
            reference_line = match.group("rest").partition("\n")[0]
            bank_id = text(reference_line.partition("//")[2], 300)
            details = ""
            if index + 1 < len(tags) and tags[index + 1].group(1) == "86":
                details = tags[index + 1].group(2).strip()
                index += 1
            name, counterparty_iban, purpose = _mt940_purpose(details or rest)
            rows.append({
                "booking_date": booking_date,
                "value_date": value_date,
                "amount_cents": cents,
                "currency": statement_currency,
                "counterparty_name": name,
                "counterparty_iban": counterparty_iban,
                "purpose": purpose,
                "bank_transaction_id": bank_id,
                "end_to_end_id": "",
                "mandate_id": "",
                "raw": {"mt940_61": payload[:4000], "mt940_86": details[:8000]},
            })
            dates.append(booking_date)
            index += 1
        if rows:
            statements.append(ParsedStatement(
                format="mt940", account_iban=iban, account_reference=account_ref,
                currency=statement_currency, period_start=min(dates), period_end=max(dates),
                statement_id=text(statement_match.group(1) if statement_match else "", 200),
                transactions=rows,
            ))
    if not statements:
        raise ValueError("MT940-Datei enthält keine Buchungen")
    return statements


def parse_statement_bytes(data: bytes | bytearray | memoryview, filename: str = "") -> list[ParsedStatement]:
    raw = _checked_bytes(data)
    stripped = raw.lstrip()
    suffix = Path(filename or "").suffix.casefold()
    if stripped.startswith(b"<") or suffix in {".xml", ".camt"}:
        return parse_camt(raw)
    text_head = _decode_text(raw[: min(len(raw), 16_384)])
    if re.search(r"^:20:", text_head, re.MULTILINE) and ":61:" in text_head:
        return parse_mt940(raw)
    return parse_csv(raw)


class FinanceStatementImporter:
    """Preview and commit statement imports without modifying source transactions."""

    def __init__(self, store: FinanceStore):
        self.store = store

    def _account(self, actor: str, account_id: str) -> dict[str, Any]:
        candidates = [row for row in self.store.accounts(actor) if row["account_id"] == account_id]
        if not candidates:
            raise ValueError("Konto wurde nicht gefunden")
        return candidates[0]

    def _match_account(self, statement: ParsedStatement, actor: str, account_id: str = "") -> dict[str, Any] | None:
        if account_id:
            account = self._account(actor, account_id)
            if statement.account_iban and account.get("iban") and statement.account_iban != account.get("iban"):
                raise ValueError("IBAN des Kontoauszugs passt nicht zum ausgewählten Konto")
            return account
        if statement.account_iban:
            return self.store.account_by_iban(statement.account_iban, actor)
        return None

    def preview(self, data: bytes, filename: str, actor: str, *, account_id: str = "") -> dict[str, Any]:
        raw = _checked_bytes(data)
        digest = hashlib.sha256(raw).hexdigest()
        statements = parse_statement_bytes(raw, filename)
        result: list[dict[str, Any]] = []
        totals = {"new": 0, "existing": 0, "possible_duplicate": 0, "unmatched_account": 0}
        for index, statement in enumerate(statements):
            account = self._match_account(statement, actor, account_id)
            preview_rows = [{**row, "source_type": statement.format} for row in statement.transactions]
            states = (self.store.preview_bank_transaction_states(account["account_id"], actor, preview_rows)
                      if account else ["unmatched_account"] * len(statement.transactions))
            transaction_rows: list[dict[str, Any]] = []
            for transaction, state in zip(statement.transactions, states, strict=True):
                totals[state] += 1
                unverified = (
                    statement.format == "csv" and bool(transaction.get("counterparty_iban"))
                    and not confirmed_csv_counterparty_iban(transaction)
                )
                transaction_rows.append({
                    **transaction, "preview_state": state, "counterparty_iban_unverified": unverified,
                })
            result.append({
                "statement_index": index,
                "format": statement.format,
                "statement_id": statement.statement_id,
                "account_iban": statement.account_iban,
                "account_reference": statement.account_reference,
                "matched_account": account,
                "period_start": statement.period_start,
                "period_end": statement.period_end,
                "currency": statement.currency,
                "transactions": transaction_rows,
            })
        return {"filename": Path(filename or "kontoauszug").name, "sha256": digest, "statements": result, "summary": totals}

    def commit(self, data: bytes, filename: str, actor: str, *, account_id: str = "", statement_index: int = 0) -> dict[str, Any]:
        raw = _checked_bytes(data)
        digest = hashlib.sha256(raw).hexdigest()
        statements = parse_statement_bytes(raw, filename)
        if not 0 <= int(statement_index) < len(statements):
            raise ValueError("Kontoauszug-Auswahl ist ungültig")
        statement_index = int(statement_index)
        statement = statements[statement_index]
        account = self._match_account(statement, actor, account_id)
        if account is None:
            raise ValueError("Kontoauszug konnte keinem vorhandenen Konto zugeordnet werden")
        with self.store.statement_import_transaction() as transaction_db:
            legacy_batch = self.store.legacy_import_batch(account["account_id"], digest, actor, _transaction=transaction_db)
            legacy_index = -1
            if legacy_batch is not None:
                # The old batch stored dates/row count/format, not the index.
                # Only an unambiguous exact match within the unchanged file
                # can identify that prior section. Never guess or rewrite.
                matches = [
                    i for i, candidate in enumerate(statements)
                    if (candidate.format, candidate.period_start, candidate.period_end, len(candidate.transactions))
                    == (legacy_batch["source_type"], legacy_batch["period_start"],
                        legacy_batch["period_end"], legacy_batch["row_count"])
                    and (not candidate.account_iban or not account.get("iban") or candidate.account_iban == account["iban"])
                ]
                if len(matches) != 1:
                    raise LegacyStatementAmbiguous("Altimport nicht eindeutig einem Auszugsabschnitt zuordenbar; bitte Bestand prüfen")
                legacy_index = matches[0]
            batch, created = self.store.create_import_batch(account["account_id"], {
                "statement_index": statement_index,
                "source_type": statement.format,
                "source_name": Path(filename or "kontoauszug").name,
                "file_sha256": digest,
                "period_start": statement.period_start,
                "period_end": statement.period_end,
                "row_count": len(statement.transactions),
            }, actor, legacy_batch_id=legacy_batch["batch_id"] if legacy_batch else "",
                legacy_statement_index=legacy_index, _transaction=transaction_db)
            if not created:
                if batch["statement_index"] == -1:
                    # An old header identifies the source section, not whether
                    # every row survived the previous non-atomic import path.
                    return {"status": "legacy_recorded", "batch": batch, "account": account,
                            "created": 0, "existing": None, "source_row_count": len(statement.transactions),
                            "possible_duplicates": None}
                return {"status": "already_imported", "batch": batch, "created": 0, "existing": len(statement.transactions), "possible_duplicates": 0}
            created_count = existing_count = duplicate_count = 0
            imported: list[dict[str, Any]] = []
            for transaction in statement.transactions:
                values = dict(transaction)
                values["account_id"] = account["account_id"]
                values["import_batch_id"] = batch["batch_id"]
                row, state = self.store.import_bank_transaction(values, actor, _transaction=transaction_db)
                imported.append(row)
                if state == "created":
                    created_count += 1
                elif state == "existing":
                    existing_count += 1
                else:
                    duplicate_count += 1
            return {
                "status": "imported",
                "batch": batch,
                "account": account,
                "created": created_count,
                "existing": existing_count,
                "possible_duplicates": duplicate_count,
                "transactions": imported,
            }

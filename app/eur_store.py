"""Small, auditable receipt book for a simple German EÜR workflow."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import tempfile
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, BinaryIO
from unicodedata import normalize

from .document_store import CONTROL_DIR, DocumentStore, atomic_json_write, utc_now
from .file_lock import exclusive_file_lock


MONEY = Decimal("0.01")
RECEIPT_FILE = "eur-receipts.json"
DIRECTIONS = {"income", "expense"}
PAYMENT_METHODS = {"bank", "cash", "card", "paypal", "other"}


def _money(value: Any, label: str) -> Decimal:
    try:
        result = Decimal(str(value).strip().replace(" ", "").replace(",", ".")).quantize(MONEY, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{label} ist keine gültige Zahl") from exc
    if not result.is_finite() or result < 0:
        raise ValueError(f"{label} darf nicht negativ sein")
    return result


def _iso_date(value: Any, label: str, *, required: bool = True) -> str:
    text = str(value or "").strip()
    if not text and not required:
        return ""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise ValueError(f"{label} ist kein gültiges Datum") from exc


MAX_PAIRED_ORIGINAL_BYTES = 16 * 1024 * 1024



class ReceiptOriginalError(ValueError):
    """Information safe to show to the owner attaching a receipt file."""


def _fingerprint(stream: BinaryIO, max_bytes: int) -> str:
    stream.seek(0)
    digest, size = hashlib.sha256(), 0
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        size += len(chunk)
        if size > max_bytes:
            raise ReceiptOriginalError("Die Originaldatei überschreitet die zulässige Größe.")
        digest.update(chunk)
    if not size:
        raise ReceiptOriginalError("Die Originaldatei ist leer.")
    stream.seek(0)
    return digest.hexdigest()


def _archive_metadata(document: dict, fingerprint: str) -> dict[str, str]:
    if document.get("sha256") != fingerprint:
        raise ValueError("Die Prüfsumme der archivierten Datei stimmt nicht.")
    return {"document_id": str(document["document_id"]), "document_sha256": fingerprint,
            "document_name": Path(str(document.get("last_path", "Beleg"))).name}


def _row_for_digest(rows: list[dict], actor: str, digest: str) -> dict | None:
    return next((row for row in rows if row.get("owner") == actor and (
        row.get("document_sha256") == digest or
        (row.get("alternate_document") or {}).get("document_sha256") == digest
    )), None)


def _looks_like_pdf(source: BinaryIO) -> bool:
    source.seek(0)
    is_pdf = source.read(8).startswith(b"%PDF-")
    source.seek(0)
    return is_pdf


def _verify_invoice_identity(source: BinaryIO, row: dict, *, take_tax: bool = False) -> dict[str, str]:
    from .eur_invoice_print import MAX_XML_BYTES, invoice_identity, invoice_tax_totals

    source.seek(0)
    data = source.read(MAX_XML_BYTES + 1)
    if len(data) > MAX_XML_BYTES:
        raise ReceiptOriginalError("Die XRechnung ist größer als 2 MiB.")
    try:
        if take_tax:
            identity, net, tax = invoice_tax_totals(io.BytesIO(data))
        else:
            identity = invoice_identity(io.BytesIO(data))
    except ValueError as exc:
        raise ReceiptOriginalError("Eine lesbare XRechnung im Standardprofil mit eindeutigen Werten wird benötigt.") from exc
    reference, issued, seller, buyer, currency, total = identity
    party = seller if row["direction"] == "expense" else buyer
    if (reference != row["receipt_number"] or issued != row["receipt_date"]
            or currency != row["currency"] or Decimal(total) != Decimal(row["gross"])
            or normalize("NFC", party).casefold() != normalize("NFC", " ".join(row["party"].split())).casefold()):
        raise ReceiptOriginalError("Nummer, Belegdatum, Geschäftspartner, Währung oder Bruttobetrag der XRechnung weichen ab.")
    source.seek(0)
    if not take_tax:
        return {}
    net_amount, tax_amount = Decimal(net), Decimal(tax)
    if (net_amount < 0 or net_amount != net_amount.quantize(MONEY)
            or net_amount + tax_amount != Decimal(total)):
        raise ReceiptOriginalError("Netto und Umsatzsteuer aus der XRechnung ergeben nicht den Bruttobetrag.")
    return {"net": f"{net_amount:.2f}", "tax": f"{tax_amount:.2f}", "vat_rate": "", "tax_source": "xrechnung"}


def _receipt_identity(values: dict, direction: str, gross: Decimal, receipt_date: str) -> dict[str, str]:
    return {
        "direction": direction, "gross": f"{gross:.2f}", "receipt_date": receipt_date,
        "party": str(values.get("party", "")).strip()[:200],
        "receipt_number": str(values.get("receipt_number", "")).strip()[:120],
    }


def _manual_tax(gross: Decimal, vat_rate: Decimal) -> dict[str, str]:
    tax = (gross * vat_rate / (Decimal("100") + vat_rate)).quantize(MONEY, rounding=ROUND_HALF_UP)
    return {"net": f"{gross - tax:.2f}", "tax": f"{tax:.2f}", "vat_rate": f"{vat_rate.normalize():f}"}


class EurReceiptStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.path = self.root / CONTROL_DIR / RECEIPT_FILE
        self.lock = self.root / CONTROL_DIR / ".eur-receipts.lock"
        self.documents = DocumentStore(self.root)

    def _read(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {"receipts": []}
        if not isinstance(payload, dict) or not isinstance(payload.get("receipts"), list):
            return {"receipts": []}
        return payload

    def list(self, actor: str, *, is_admin: bool = False, year: int | None = None) -> list[dict[str, Any]]:
        rows = [row for row in self._read()["receipts"] if is_admin or row.get("owner") == actor]
        if year is not None:
            rows = [row for row in rows if str(row.get("receipt_date", "")).startswith(f"{year:04d}-")]
        return sorted((self.with_checks(row) for row in rows), key=lambda row: (row.get("receipt_date", ""), row.get("created_at", "")), reverse=True)

    def get(self, receipt_id: str, actor: str, *, is_admin: bool = False) -> dict[str, Any]:
        row = next((item for item in self._read()["receipts"] if item.get("receipt_id") == receipt_id), None)
        if row is None or (not is_admin and row.get("owner") != actor):
            raise ValueError("Beleg nicht gefunden")
        return self.with_checks(row)

    @staticmethod
    def with_checks(row: dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        checks = {
            "document": bool(row.get("document_id")),
            "receipt_date": bool(row.get("receipt_date")),
            "payment_date": bool(row.get("payment_date")),
            "party": bool(str(row.get("party", "")).strip()),
            "amount": Decimal(str(row.get("gross", "0"))) > 0,
            "category": bool(str(row.get("category", "")).strip()),
            "business_purpose": row.get("direction") == "income" or bool(str(row.get("business_purpose", "")).strip()),
        }
        result["checks"] = checks
        result["complete"] = all(checks.values())
        result["status"] = "reviewed" if row.get("reviewed_at") else ("ready" if result["complete"] else "incomplete")
        return result

    @staticmethod
    def validate_create(values: dict[str, Any]) -> tuple[str, str, Decimal, Decimal, str, str]:
        """Validate receipt metadata before the original file is persisted."""
        direction = str(values.get("direction", "")).strip()
        if direction not in DIRECTIONS:
            raise ValueError("Belegart muss Einnahme oder Ausgabe sein")
        payment_method = str(values.get("payment_method", "bank")).strip()
        if payment_method not in PAYMENT_METHODS:
            raise ValueError("Unbekannte Zahlungsart")
        gross = _money(values.get("gross"), "Bruttobetrag")
        vat_rate = _money(values.get("vat_rate", "0"), "Umsatzsteuersatz")
        if vat_rate > Decimal("100"):
            raise ValueError("Umsatzsteuersatz darf höchstens 100 % betragen")
        receipt_date = _iso_date(values.get("receipt_date"), "Belegdatum")
        payment_date = _iso_date(values.get("payment_date"), "Zahlungsdatum", required=False)
        return direction, payment_method, gross, vat_rate, receipt_date, payment_date

    def create_from_upload(
        self, values: dict[str, Any], stream: BinaryIO, filename: str, actor: str, *, max_bytes: int,
    ) -> tuple[dict[str, Any], bool]:
        """Archive once per owner and original bytes, even on parallel retries."""
        from .v2.storage_runtime import import_document

        direction, _, gross, _, receipt_date, _ = self.validate_create(values)
        tax_source = values.get("tax_source", "manual")
        if tax_source not in ("manual", "xrechnung"):
            raise ReceiptOriginalError("Die Quelle für die Umsatzsteuer ist ungültig.")
        fingerprint = _fingerprint(stream, max_bytes)
        # A fixed set of 16 locks protects same-hash arrivals without creating
        # a persistent lock for every uploaded file. Other writes use self.lock.
        with self._intake_lock(fingerprint):
            prior = _row_for_digest(self._read()["receipts"], actor, fingerprint)
            if prior is not None:
                return self.with_checks(prior), False
            taxes = {}
            if tax_source == "xrechnung":
                identity = _receipt_identity(values, direction, gross, receipt_date)
                taxes = _verify_invoice_identity(stream, {**identity, "currency": "EUR"}, take_tax=True)
            document = import_document(self.root, actor, stream, filename, archive=True, max_bytes=max_bytes)
            return self._create(values, _archive_metadata(document, fingerprint), actor, taxes), True

    def _intake_lock(self, digest: str):
        return exclusive_file_lock(self.lock.with_name(f".eur-intake-{digest[0]}.lock"))

    def attach_original(self, receipt_id: str, revision: str, stream: BinaryIO, filename: str,
                        actor: str, *, max_bytes: int) -> dict:
        """Attach one complementary PDF or XML; keep the accounting record intact."""
        from .eur_period_exports import write_receipt_original
        from .v2.storage_runtime import import_document, storage_for

        try:
            self.get(receipt_id, actor)
        except ValueError as exc:
            raise PermissionError("Beleg nicht gefunden.") from exc
        limit = min(max_bytes, MAX_PAIRED_ORIGINAL_BYTES)
        fingerprint = _fingerprint(stream, limit)
        upload_pdf = _looks_like_pdf(stream)
        with self._intake_lock(fingerprint), exclusive_file_lock(self.lock):
            payload = self._read()
            rows = payload["receipts"]
            row = next((item for item in rows if item.get("receipt_id") == receipt_id
                        and item.get("owner") == actor), None)
            if row is None:
                raise PermissionError("Beleg nicht gefunden.")
            if _row_for_digest(rows, actor, fingerprint) is not None:
                raise ReceiptOriginalError("Diese Originaldatei ist bereits erfasst.")
            if row.get("updated_at") != revision or row.get("alternate_document"):
                raise ReceiptOriginalError("Der Beleg wurde geändert oder hat bereits eine zweite Originaldatei.")
            # Check access and the exact archived bytes before linking anything.
            with tempfile.SpooledTemporaryFile(max_size=2 * 1024 * 1024, mode="w+b") as primary:
                write_receipt_original(storage_for(self.root, actor), row, primary, limit)
                if _looks_like_pdf(primary) == upload_pdf:
                    raise ReceiptOriginalError("Nur ein PDF und eine XRechnung können als Paar hinzugefügt werden.")
                _verify_invoice_identity(primary if upload_pdf else stream, row)
            document = import_document(self.root, actor, stream, filename, archive=True, max_bytes=limit)
            alternate = {**_archive_metadata(document, fingerprint), "format": "pdf" if upload_pdf else "xml"}
            row["alternate_document"] = alternate
            row["updated_at"] = utc_now()
            atomic_json_write(self.path, payload)
        self.documents.history.record("eur_receipt_original_attached", actor, "eur-receipt", receipt_id, alternate)
        return self.with_checks(row)

    @staticmethod
    def _tax_preview_revision(row: dict) -> str:
        # A same-second edit still invalidates the preview.
        values = {key: value for key, value in row.items() if key not in {"checks", "complete", "status"}}
        return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    def _read_archived_tax(self, row: dict, actor: str) -> dict[str, str]:
        from .eur_invoice_print import MAX_XML_BYTES
        from .eur_period_exports import write_receipt_original
        from .v2.storage_runtime import storage_for

        if row.get("reviewed_at") or row.get("tax_source") == "xrechnung":
            raise ReceiptOriginalError("Nur offene Belege mit manuell erfasster Steuer lassen sich übernehmen.")
        alternate = row.get("alternate_document") or {}
        target = alternate if alternate.get("format") == "xml" else row
        with tempfile.SpooledTemporaryFile(max_size=MAX_XML_BYTES, mode="w+b") as source:
            write_receipt_original(storage_for(self.root, actor), target, source, MAX_XML_BYTES)
            return _verify_invoice_identity(source, row, take_tax=True)

    def preview_archived_tax(self, receipt_id: str, actor: str) -> tuple[dict, dict, str]:
        try:
            row = self.get(receipt_id, actor)
        except ValueError as exc:
            raise PermissionError("Beleg nicht gefunden.") from exc
        return row, self._read_archived_tax(row, actor), self._tax_preview_revision(row)

    def apply_archived_tax(self, receipt_id: str, actor: str, revision: str) -> None:
        with exclusive_file_lock(self.lock):
            payload = self._read()
            row = next((item for item in payload["receipts"] if item.get("receipt_id") == receipt_id
                        and item.get("owner") == actor), None)
            if row is None:
                raise PermissionError("Beleg nicht gefunden.")
            if self._tax_preview_revision(row) != revision:
                raise ReceiptOriginalError("Der Beleg wurde seit der Vorschau geändert. Bitte erneut prüfen.")
            taxes = self._read_archived_tax(row, actor)
            before = {key: row.get(key) for key in ("net", "tax", "vat_rate")}
            row.update(taxes, updated_at=utc_now())
            atomic_json_write(self.path, payload)
        self.documents.history.record("eur_receipt_xml_tax_applied", actor, "eur-receipt", receipt_id,
                                      {"before": before, "after": taxes})

    def _create(self, values: dict[str, Any], document: dict[str, Any], actor: str, taxes: dict[str, str]) -> dict[str, Any]:
        direction, payment_method, gross, vat_rate, receipt_date, payment_date = self.validate_create(values)
        now = utc_now()
        row = {
            "receipt_id": uuid.uuid4().hex,
            "owner": actor,
            **_receipt_identity(values, direction, gross, receipt_date),
            "payment_date": payment_date,
            "category": str(values.get("category", "")).strip()[:160],
            "business_purpose": str(values.get("business_purpose", "")).strip()[:500],
            "payment_method": payment_method,
            **(taxes or _manual_tax(gross, vat_rate)),
            "currency": "EUR",
            "document_id": str(document["document_id"]),
            "document_name": str(document["document_name"]),
            "document_sha256": str(document["document_sha256"]),
            "note": str(values.get("note", "")).strip()[:1000],
            "created_at": now, "created_by": actor, "updated_at": now,
            "reviewed_at": "", "reviewed_by": "",
        }
        with exclusive_file_lock(self.lock):
            payload = self._read(); payload["receipts"].append(row); atomic_json_write(self.path, payload)
        self.documents.history.record("eur_receipt_created", actor, "eur-receipt", row["receipt_id"], row)
        return self.with_checks(row)

    def set_reviewed(self, receipt_id: str, reviewed: bool, actor: str, *, is_admin: bool = False) -> dict[str, Any]:
        with exclusive_file_lock(self.lock):
            payload = self._read()
            row = next((item for item in payload["receipts"] if item.get("receipt_id") == receipt_id), None)
            if row is None or (not is_admin and row.get("owner") != actor):
                raise ValueError("Beleg nicht gefunden")
            checked = self.with_checks(row)
            if reviewed and not checked["complete"]:
                raise ValueError("Unvollständige Belege können nicht als geprüft markiert werden")
            row["reviewed_at"] = utc_now() if reviewed else ""
            row["reviewed_by"] = actor if reviewed else ""
            row["updated_at"] = utc_now()
            atomic_json_write(self.path, payload)
        event = "eur_receipt_reviewed" if reviewed else "eur_receipt_reopened"
        self.documents.history.record(event, actor, "eur-receipt", receipt_id, {"reviewed": reviewed})
        return self.with_checks(row)

    def update(self, receipt_id: str, values: dict[str, Any], actor: str, *, is_admin: bool = False) -> dict[str, Any]:
        direction = str(values.get("direction", "")).strip()
        payment_method = str(values.get("payment_method", "")).strip()
        if direction not in DIRECTIONS: raise ValueError("Belegart muss Einnahme oder Ausgabe sein")
        if payment_method not in PAYMENT_METHODS: raise ValueError("Unbekannte Zahlungsart")
        gross = _money(values.get("gross"), "Bruttobetrag")
        identity = _receipt_identity(values, direction, gross, _iso_date(values.get("receipt_date"), "Belegdatum"))
        with exclusive_file_lock(self.lock):
            payload = self._read(); row = next((item for item in payload["receipts"] if item.get("receipt_id") == receipt_id), None)
            if row is None or (not is_admin and row.get("owner") != actor): raise ValueError("Beleg nicht gefunden")
            if row.get("reviewed_at"): raise ValueError("Geprüfte Belege müssen vor einer Änderung wieder geöffnet werden")
            from_xml = row.get("tax_source") == "xrechnung"
            if (from_xml or row.get("alternate_document")) and any(row[key] != value for key, value in identity.items()):
                raise ValueError("Die geprüften Identitätsdaten der Originaldatei bleiben unverändert.")
            taxes = {}
            if from_xml:
                if str(values.get("vat_rate", "")).strip():
                    raise ValueError("Steuerbeträge aus der XRechnung bleiben unverändert.")
            else:
                rate = _money(values.get("vat_rate", "0"), "Umsatzsteuersatz")
                if rate > Decimal("100"):
                    raise ValueError("Umsatzsteuersatz darf höchstens 100 % betragen")
                taxes = _manual_tax(gross, rate)
            if ((direction != row["direction"] or f"{gross:.2f}" != row["gross"]
                 or payment_method != row["payment_method"])
                    and (self.root / CONTROL_DIR / "finance.sqlite3").is_file()):
                from .finance_store import FinanceStore

                if FinanceStore(self.root).eur_receipt_matches(row["owner"], receipt_id):
                    raise ValueError("Betrag, Art und Zahlungsart eines zugeordneten Belegs bleiben unverändert")
            row.update({
                **identity,
                "payment_date": _iso_date(values.get("payment_date"), "Zahlungsdatum", required=False),
                "category": str(values.get("category", "")).strip()[:160], "business_purpose": str(values.get("business_purpose", "")).strip()[:500],
                "payment_method": payment_method, **taxes, "note": str(values.get("note", "")).strip()[:1000], "updated_at": utc_now(),
            })
            atomic_json_write(self.path, payload)
        self.documents.history.record("eur_receipt_updated", actor, "eur-receipt", receipt_id, row)
        return self.with_checks(row)

    @staticmethod
    def summary(rows: list[dict[str, Any]]) -> dict[str, str | int]:
        result: dict[str, Any] = {"count": len(rows), "income": Decimal("0"), "expense": Decimal("0"), "tax_income": Decimal("0"), "tax_expense": Decimal("0"), "incomplete": 0}
        for row in rows:
            result[row["direction"]] += Decimal(row["gross"])
            result[f"tax_{row['direction']}"] += Decimal(row["tax"])
            if not row.get("complete"): result["incomplete"] += 1
        result["surplus"] = result["income"] - result["expense"]
        return {key: (f"{value:.2f}" if isinstance(value, Decimal) else value) for key, value in result.items()}

    @staticmethod
    def _csv_safe_text(value: Any) -> str:
        """Prevent spreadsheet formula execution in untrusted receipt text."""
        text = str(value)
        if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
            return "'" + text
        return text

    @staticmethod
    def csv_bytes(rows: list[dict[str, Any]]) -> bytes:
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(["Beleg-ID", "Art", "Belegdatum", "Zahlungsdatum", "Geschäftspartner", "Belegnummer", "Kategorie", "Zweck", "Brutto EUR", "Netto EUR", "Steuer EUR", "Steuersatz %", "Zahlungsart", "Status", "Dokument", "SHA-256", "USt.-Quelle"])
        for row in rows:
            writer.writerow([row["receipt_id"], row["direction"], row["receipt_date"], row["payment_date"], EurReceiptStore._csv_safe_text(row["party"]), EurReceiptStore._csv_safe_text(row["receipt_number"]), EurReceiptStore._csv_safe_text(row["category"]), EurReceiptStore._csv_safe_text(row["business_purpose"]), row["gross"], row["net"], row["tax"], row["vat_rate"], row["payment_method"], row["status"], EurReceiptStore._csv_safe_text(row["document_name"]), row["document_sha256"], "XRechnung" if row.get("tax_source") == "xrechnung" else "Manuell"])
        return ("\ufeff" + output.getvalue()).encode("utf-8")

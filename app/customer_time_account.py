"""Customer service-time entitlements, independent of invoices and monetary credit."""
from __future__ import annotations

import json
import re
import uuid
from datetime import date
from pathlib import Path

from .document_store import CONTROL_DIR, atomic_json_write, utc_now
from .file_lock import exclusive_file_lock

CADENCES = (1, 5, 10, 15, 30, 60)


class TimeAccountError(ValueError):
    """Stable validation code; routes translate it without exposing file data."""


def duration_minutes(value: str, *, allow_zero: bool = False) -> int:
    match = re.fullmatch(r"([0-9]{1,4}):([0-5][0-9])", value.strip())
    if not match:
        raise TimeAccountError("duration")
    minutes = int(match[1]) * 60 + int(match[2])
    if not minutes and not allow_zero:
        raise TimeAccountError("duration")
    return minutes


def format_duration(minutes: int) -> str:
    hours, remainder = divmod(abs(minutes), 60)
    return f"{'-' if minutes < 0 else ''}{hours}:{remainder:02d}"


def _month(value: str) -> str:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
        raise TimeAccountError("month")
    try:
        parsed = date.fromisoformat(value + "-01")
    except ValueError as exc:
        raise TimeAccountError("month") from exc
    if not 1900 <= parsed.year <= 9998:
        raise TimeAccountError("month")
    return value


def next_month(value: str) -> str:
    parsed = date.fromisoformat(_month(value) + "-01")
    return f"{parsed.year + (parsed.month == 12):04d}-{parsed.month % 12 + 1:02d}"


def _text(value: str, limit: int, code: str) -> str:
    value = value.strip()
    if not value or len(value) > limit or any(ord(char) < 32 and char not in "\r\n\t" for char in value):
        raise TimeAccountError(code)
    return value


def _summary(period: dict) -> dict:
    entries = period["entries"]
    reversed_ids = {row["reverses"] for row in entries if row.get("reverses")}
    work = sum(row["charged_minutes"] for row in entries if row["kind"] == "work")
    actual = sum(row["actual_minutes"] for row in entries if row["kind"] == "work")
    travel = sum(row["actual_minutes"] for row in entries if row["kind"] == "travel")
    return {
        **period, "work_minutes": work, "actual_work_minutes": actual, "travel_minutes": travel,
        "remaining_minutes": period["allocation_minutes"] + period["carry_minutes"] - work,
        "entries": [{**row, "reversed": row["entry_id"] in reversed_ids} for row in entries],
    }


class CustomerTimeAccountStore:
    """One monthly account per existing contact; append bookings and reversals.

    Opening the next month closes its predecessor in the same atomic write.
    No money, tax, invoice/payment status or source work record is modified.
    """

    def __init__(self, root: str | Path):
        self.path = Path(root).resolve() / CONTROL_DIR / "customer-time-accounts.json"
        self.lock = self.path.with_name(".customer-time-accounts.lock")

    def _read(self) -> dict:
        # Never silently replace a damaged ledger with an empty account.
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "accounts": {}}
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise TimeAccountError("unavailable") from exc
        if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("accounts"), dict):
            raise TimeAccountError("unavailable")
        return data

    def _write(self, data: dict) -> None:
        try:
            atomic_json_write(self.path, data)
        except OSError as exc:
            raise TimeAccountError("unavailable") from exc

    def periods(self, contact_id: str) -> list[dict]:
        try:
            periods = self._read()["accounts"].get(contact_id, [])
            return [{**_summary(period), "closed": index != len(periods) - 1}
                    for index, period in enumerate(periods)]
        except (KeyError, TypeError, AttributeError) as exc:
            raise TimeAccountError("unavailable") from exc

    def open_period(self, contact_id: str, *, month: str, allocation: str, cadence: str,
                    rollover: str, expected_entry_count: str, actor: str) -> None:
        month = _month(month)
        minutes = duration_minutes(allocation, allow_zero=True)
        if cadence not in {str(value) for value in CADENCES}:
            raise TimeAccountError("cadence")
        with exclusive_file_lock(self.lock):
            data = self._read()
            periods = data["accounts"].setdefault(contact_id, [])
            carry, expired = 0, 0
            if periods:
                previous = periods[-1]
                if month != next_month(previous["month"]):
                    raise TimeAccountError("period_order")
                if expected_entry_count != str(len(previous["entries"])):
                    raise TimeAccountError("stale")
                if rollover not in {"carry", "expire"}:
                    raise TimeAccountError("rollover")
                remainder = max(0, _summary(previous)["remaining_minutes"])
                if rollover == "carry":
                    carry = remainder
                else:
                    expired = remainder
            elif rollover != "initial" or expected_entry_count != "0":
                raise TimeAccountError("stale")
            periods.append({
                "month": month, "allocation_minutes": minutes, "cadence": int(cadence),
                "carry_minutes": carry, "expired_minutes": expired, "rollover": rollover,
                "previous_month": periods[-1]["month"] if periods else "",
                "created_at": utc_now(), "created_by": actor, "entries": [],
            })
            self._write(data)

    @staticmethod
    def _active(data: dict, contact_id: str, month: str) -> tuple[list[dict], dict]:
        periods = data["accounts"].get(contact_id, [])
        if not periods or periods[-1]["month"] != month:
            raise TimeAccountError("closed")
        return periods, periods[-1]

    def book(self, contact_id: str, *, month: str, service_date: str, duration: str,
             kind: str, reference: str, description: str, actor: str) -> None:
        minutes = duration_minutes(duration)
        try:
            parsed = date.fromisoformat(service_date)
        except ValueError as exc:
            raise TimeAccountError("date") from exc
        if parsed.isoformat() != service_date or service_date[:7] != month:
            raise TimeAccountError("date")
        if kind not in {"work", "travel"}:
            raise TimeAccountError("kind")
        reference = _text(reference, 200, "reference")
        description = _text(description, 1000, "description")
        with exclusive_file_lock(self.lock):
            data = self._read()
            periods, active = self._active(data, contact_id, month)
            if any(row["reference"].casefold() == reference.casefold()
                   for period in periods for row in period["entries"] if not row.get("reverses")):
                raise TimeAccountError("duplicate")
            cadence = active["cadence"]
            charged = ((minutes + cadence - 1) // cadence) * cadence if kind == "work" else 0
            active["entries"].append({
                "entry_id": uuid.uuid4().hex, "kind": kind, "service_date": service_date,
                "actual_minutes": minutes, "charged_minutes": charged, "reference": reference,
                "description": description, "created_at": utc_now(), "created_by": actor,
            })
            self._write(data)

    def reverse(self, contact_id: str, *, month: str, entry_id: str, reason: str, actor: str) -> None:
        reason = _text(reason, 1000, "description")
        with exclusive_file_lock(self.lock):
            data = self._read()
            _, active = self._active(data, contact_id, month)
            entries = active["entries"]
            original = next((row for row in entries if row["entry_id"] == entry_id and not row.get("reverses")), None)
            if original is None or any(row.get("reverses") == entry_id for row in entries):
                raise TimeAccountError("reversal")
            entries.append({
                **original, "entry_id": uuid.uuid4().hex, "reverses": entry_id,
                "actual_minutes": -original["actual_minutes"], "charged_minutes": -original["charged_minutes"],
                "description": reason, "created_at": utc_now(), "created_by": actor,
            })
            self._write(data)

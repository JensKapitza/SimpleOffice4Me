"""One-use review receipts for an explicitly selected statement row and booking.

This module registers no route, global registry, background job or finance mutation.
Only a bounded authenticated, CSRF-protected POST may issue or consume one.
A receipt is process-local: worker replacement or routing to a different
worker requires another review, never a fallback to submitted row data.
"""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
from threading import Lock
from time import monotonic
from typing import Callable

from flask import current_app, g, request, session

from .finance_scan_archived_source import ScanSource
from .finance_scan_evidence_links import (
    MAX_BOOKINGS_PER_DAY, ReviewedScanRow, ReviewedSelection, candidate_set_digest, matching_day_candidates,
)
from .finance_store import FinanceStore
from .finance_web_response import finance_session_is_current

REVIEW_TTL_SECONDS = 300
MAX_OWNER_RECEIPTS = 3
MAX_RECEIPTS = 100
_ID = re.compile(r"[A-Za-z0-9_-]{1,100}", re.ASCII)
_PROFILE = re.compile(r"[0-9a-f]{32}", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)


def _unavailable():
    return PermissionError("scan review unavailable")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class ReviewIdentity:
    owner_key: str
    actor: str
    installation: str = field(repr=False)
    session_binding: str = field(repr=False)
    auth_version: int


def review_request_identity() -> ReviewIdentity:
    """Derive identity only from the actual current request, never form IDs.

    The caller must apply its compact URL-encoded body guard before form
    parsing. CSRF is checked here even if a test configuration disables the
    global guard. Neither cookie values nor raw CSRF enter the registry.
    """
    actor = g.get("user")
    csrf = session.get("_csrf_token")
    if (request.method != "POST" or actor is None or session.get("user_id") != actor["id"]
            or type(actor["id"]) is not int or actor["id"] <= 0
            or type(session.get("auth_version")) is not int
            or not finance_session_is_current(documents=True)
            or not isinstance(csrf, str) or not 32 <= len(csrf) <= 128 or not csrf.isascii()):
        raise _unavailable()
    form = request.form.getlist("_csrf_token")
    header = request.headers.getlist("X-CSRF-Token")
    if (len(form) > 1 or len(header) > 1 or not (form or header)
            or any(not item.isascii() or not hmac.compare_digest(item, csrf) for item in form + header)):
        raise _unavailable()

    key = current_app.secret_key
    if not isinstance(key, (str, bytes)) or not key:
        raise _unavailable()
    key = key.encode() if isinstance(key, str) else key

    def keyed(parts):
        return hmac.new(key,
                        json.dumps(parts, separators=(",", ":")).encode(),
                        hashlib.sha256).hexdigest()

    install = keyed(["scan-review-installation-v1", str(Path(current_app.config["DATABASE"]).resolve()),
                     str(Path(current_app.config["DOCUMENT_ROOT"]).resolve())])
    version = session["auth_version"]
    user_id = actor["id"]
    binding = keyed(["scan-review-session-v1", install, user_id, version, csrf])
    return ReviewIdentity(f"user:{user_id}", str(actor["username"]), install, binding, version)


@dataclass(frozen=True)
class ReviewBatch:
    sources: tuple[ScanSource, ...]
    statement: str
    month: str
    language: str
    snapshot_digest: str = ""
    candidates_digest: str = ""


@dataclass(frozen=True)
class ReviewTarget:
    selection: ReviewedSelection = field(repr=False)
    profile_id: str
    account_digest: str = field(repr=False)
    transaction_digest: str = field(repr=False)
    batch: ReviewBatch | None = field(default=None, repr=False)


def review_target(finance: FinanceStore, identity: ReviewIdentity, profile_id: str,
                  row: ReviewedScanRow, transaction_id: str, *, batch: ReviewBatch | None = None) -> ReviewTarget:
    """Resolve the chosen canonical ID, never match on amount/date alone.

    The caller must obtain row exclusively through reviewed_scan_row on a
    freshly authorized PDF batch and the exact still-current profile target.
    Counterparty inference is deliberately out of scope.
    """
    if (not isinstance(profile_id, str) or not _PROFILE.fullmatch(profile_id)
            or not isinstance(transaction_id, str) or not _ID.fullmatch(transaction_id)
            or not isinstance(row, ReviewedScanRow)):
        raise _unavailable()
    try:
        # Never pass is_admin=True: only the current actor's active own account.
        accounts = [item for item in finance.accounts(identity.actor)
                    if item["account_id"] == row.account_id and item["kind"] == "bank"]
        tx = finance.bank_transaction(transaction_id, identity.actor)
        if (len(accounts) != 1 or accounts[0]["currency"] != row.currency
                or tx["transaction_id"] != transaction_id or tx["account_id"] != row.account_id
                or tx["currency"] != row.currency or tx["booking_date"] != row.booking_date
                or tx["amount_cents"] != row.amount_cents):
            raise _unavailable()
        if batch is not None and batch.snapshot_digest:
            items = finance.bank_transactions(row.account_id, identity.actor, booking_from=row.booking_date,
                                              booking_to=row.booking_date, limit=MAX_BOOKINGS_PER_DAY + 1)
            if candidate_set_digest(matching_day_candidates(items, row)) != batch.candidates_digest:
                raise _unavailable()
        return ReviewTarget(ReviewedSelection(identity.owner_key, identity.actor, transaction_id, row),
                            profile_id, _digest(accounts[0]), _digest(tx), batch)
    except (ValueError, KeyError, TypeError):
        raise _unavailable() from None


# A trusted callback must rerun the authorized PDF/profile review and exact
# account/transaction lookup, then return the *current* request identity too.
# It returns None for zero/multiple matching physical rows or any stale ACL.
CurrentReview = Callable[[ReviewTarget], tuple[ReviewIdentity, ReviewTarget] | None]


@dataclass(frozen=True)
class _Pending:
    identity: ReviewIdentity = field(repr=False)
    target: ReviewTarget = field(repr=False)
    expires: float


def _current_matches(current, identity, target):
    try:
        return current is not None and current(target) == (identity, target)
    except Exception:
        return False


class ScanReviewReceipts:
    """A bounded, one-shot, opaque process-local capability for a trusted route.

    Instantiate once per serving process; a new worker or restart returns
    unavailable. No token, row text or booking data is persisted. Keep opaque
    tokens only in a no-store POST form body, never URL, log or browser storage.
    """
    def __init__(self, *, clock=monotonic):
        self._clock = clock
        self._lock = Lock()
        self._pending: dict[str, _Pending] = {}

    def _prune(self, now):
        for key in tuple(self._pending):
            if self._pending[key].expires <= now:
                del self._pending[key]

    def issue(self, identity: ReviewIdentity, target: ReviewTarget, *,
              current: CurrentReview) -> str:
        # Only a wholly fresh selection qualifies; no automatic match.
        if (target.selection.owner_key != identity.owner_key
                or target.selection.actor != identity.actor
                or not _current_matches(current, identity, target)):
            raise _unavailable()
        with self._lock:
            now = self._clock()
            self._prune(now)
            count = sum(item.identity.installation == identity.installation
                        and item.identity.owner_key == identity.owner_key for item in self._pending.values())
            if count >= MAX_OWNER_RECEIPTS or len(self._pending) >= MAX_RECEIPTS:
                raise _unavailable()
            token = secrets.token_urlsafe(32)
            digest = _digest(token)
            if digest in self._pending:
                raise _unavailable()
            self._pending[digest] = _Pending(identity, target, now + REVIEW_TTL_SECONDS)
        return token

    def discard_unreleased(self, token: str, identity: ReviewIdentity, target: ReviewTarget) -> None:
        """Discard only this freshly issued, not-yet-released receipt."""
        with self._lock:
            digest = _digest(token)
            item = self._pending.get(digest)
            if item is not None and (item.identity, item.target) == (identity, target):
                del self._pending[digest]

    def consume(self, token: str, identity: ReviewIdentity, *,
                confirmed: bool, current: CurrentReview) -> ReviewTarget:
        """Consume once before final fresh verification; no transaction write.

        A different session cannot consume another's capability. Own stale
        or failed reviews burn the capability; explicit review required again.
        The route immediately passes selection into the existing
        association store with a fresh current callback *again*, including
        its in-transaction and post-write check. No atomic cross-store claim.
        """
        if (confirmed is not True or not isinstance(token, str) or not _TOKEN.fullmatch(token)):
            raise _unavailable()
        with self._lock:
            now = self._clock()
            self._prune(now)
            digest = _digest(token)
            item = self._pending.get(digest)
            if item is None or item.identity != identity:
                raise _unavailable()
            del self._pending[digest]
        if (not _current_matches(current, identity, item.target) or self._clock() >= item.expires):
            raise _unavailable()
        return item.target

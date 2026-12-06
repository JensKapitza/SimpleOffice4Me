"""Read-only, bounded IMAP inventory for planning and checking mailbox migrations."""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from collections.abc import Iterator
from typing import Any

from .mail_client import ImapArchive, MailStore
from .mail_webclient import _LIST_RE, _decode_modified_utf7, _encode_modified_utf7

_INVENTORY_LIST_RE = re.compile(_LIST_RE.pattern, re.IGNORECASE)

MAX_FOLDERS = 250
STATUS_BUDGET_SECONDS = 30
_STATUS_FIELDS = ("MESSAGES", "UNSEEN", "UIDVALIDITY", "UIDNEXT")
_LITERAL_RE = re.compile(rb"^(.*)\{([0-9]{1,4})\}$")
_STATUS_RE = re.compile(rb"\(([^()]*)\)\s*$")
_SPECIAL_USE = {"\\sent", "\\drafts", "\\trash", "\\junk", "\\archive"}


def _folder_arg(name: str) -> str:
    encoded = _encode_modified_utf7(name)
    return '"' + encoded.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _strict_mailbox(raw: bytes) -> str:
    """Reject lossy/noncanonical names before matching or querying a mailbox."""
    text = raw.decode("ascii")
    name = _decode_modified_utf7(text)
    quoted = _folder_arg(name)
    if text.startswith('"'):
        valid = text == quoted
    else:
        valid = (text == quoted[1:-1] and re.fullmatch(r"[\x21-\x7e]+", text)
                 and not any(char in text for char in '(){%*"\\'))
    if not valid:
        raise ValueError("invalid IMAP mailbox encoding")
    return name


def _list_delimiter(raw: bytes) -> str:
    """Decode the single quoted hierarchy character, or case-insensitive NIL."""
    if raw.upper() == b"NIL":
        return ""
    value = raw[1:-1]
    if value in (rb'\\', rb'\"'):
        value = value[1:]
    elif len(value) != 1 or value in (b'"', b'\\'):
        raise ValueError("unsupported IMAP LIST delimiter; inventory incomplete")
    if not 0x20 <= value[0] <= 0x7E:
        raise ValueError("unsupported IMAP LIST delimiter; inventory incomplete")
    return value.decode("ascii")


def _response_rows(response: Any, *, status: bool) -> Iterator[bytes]:
    """Normalize imaplib's one-mailbox literal tuple plus its trailing line."""
    error = "unsupported IMAP STATUS response" if status else "unsupported IMAP LIST response; inventory incomplete"
    rows = iter(response or [])
    for row in rows:
        if row is None:
            continue
        if isinstance(row, bytes):
            yield row
            continue
        if not isinstance(row, tuple) or len(row) != 2 or not all(isinstance(part, bytes) for part in row):
            raise ValueError(error)
        header, literal = row
        match = _LITERAL_RE.fullmatch(header)
        if (match is None or len(literal) > 4096 or int(match.group(2)) != len(literal)
                or not re.fullmatch(rb"[\x20-\x7e]+", literal)):
            raise ValueError(error)
        prefix = match.group(1)
        trailer = next(rows, None)
        if status:
            if prefix or not isinstance(trailer, bytes) or not trailer.startswith(b" ("):
                raise ValueError(error)
        elif not prefix.endswith(b" ") or not isinstance(trailer, bytes) or trailer != b"":
            raise ValueError(error)
        quoted = b'"' + literal.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'
        yield prefix + quoted + trailer


def _parse_status(response: Any, folder: str) -> dict[str, int]:
    candidates = []
    for row in _response_rows(response, status=True):
        match = _STATUS_RE.search(row)
        if not match:
            raise ValueError("malformed IMAP STATUS response")
        prefix = row[:match.start()]
        if not prefix.endswith(b" ") or not prefix.strip():
            raise ValueError("malformed IMAP STATUS mailbox")
        name = _strict_mailbox(prefix.rstrip(b" "))
        if _identity(name) != _identity(folder):
            continue
        tokens = match.group(1).split()
        if len(tokens) % 2:
            raise ValueError("invalid IMAP STATUS counter pairs")
        values = {}
        for key, raw in zip(tokens[::2], tokens[1::2]):
            if not raw.isdigit() or len(raw) > 20:
                raise ValueError("invalid IMAP STATUS counter")
            name = key.decode("ascii").upper()
            if name in values:
                raise ValueError("duplicate IMAP STATUS counter")
            values[name] = int(raw)
        if not all(key in values for key in _STATUS_FIELDS):
            raise ValueError("incomplete IMAP STATUS counters")
        candidates.append(values)
    if len(candidates) != 1:
        raise ValueError("missing or ambiguous IMAP STATUS counters")
    values = candidates[0]
    if (not 0 <= values["UNSEEN"] <= values["MESSAGES"] < 2**32
            or not 0 < values["UIDVALIDITY"] < 2**32 or not 0 < values["UIDNEXT"] < 2**32):
        raise ValueError("inconsistent IMAP STATUS counters")
    return {key.lower(): values[key] for key in _STATUS_FIELDS}


def _identity(name: str) -> str:
    return "INBOX" if name.isascii() and name.upper() == "INBOX" else name


def _role(name: str, flags: set[str]) -> str:
    if _identity(name) == "INBOX":
        return "\\inbox"
    roles = sorted(flags & _SPECIAL_USE)
    return roles[0] if len(roles) == 1 else ""


def _close_inventory_connection(connection: Any, *, interrupted: bool) -> None:
    if not interrupted:
        try:
            connection.logout()
            return
        except Exception:
            logging.getLogger(__name__).warning("IMAP inventory logout failed; closing transport")
    try:
        connection.shutdown()
    except Exception:
        logging.getLogger(__name__).warning("IMAP inventory transport close failed")


def inventory_account(store: MailStore, account: dict[str, Any]) -> dict[str, Any]:
    """Only TLS login, LIST, STATUS and logout; never select or mutate mail."""
    connection = ImapArchive(store)._connect(account)
    interrupted = True
    try:
        status, response = connection.list()
        interrupted = False
        if status != "OK":
            raise RuntimeError("IMAP LIST failed")
        raw_rows = list(_response_rows(response, status=False))
        if len(raw_rows) > MAX_FOLDERS:
            raise ValueError("IMAP inventory exceeds 250 folders")
        folders = []
        seen = set()
        for raw in raw_rows:
            # Do not silently drop malformed or unsupported LIST formats.
            match = _INVENTORY_LIST_RE.fullmatch(raw) if isinstance(raw, bytes) else None
            if match is None:
                raise ValueError("unsupported IMAP LIST response; inventory incomplete")
            name = _strict_mailbox(match.group("name"))
            identity = _identity(name)
            if identity in seen:
                raise ValueError("duplicate IMAP folder name in LIST")
            seen.add(identity)
            flags = {part.decode("ascii").lower() for part in match.group("flags").split()}
            delimiter_raw = match.group("delimiter")
            delimiter = _list_delimiter(delimiter_raw)
            folders.append({"name": name, "delimiter": delimiter, "selectable": not flags.intersection({"\\noselect", "\\nonexistent"}),
                            "role": _role(name, flags), "flags": sorted(flags), "counts": None, "error": ""})
        if not any(row["selectable"] for row in folders):
            raise ValueError("no selectable IMAP folders returned")
        deadline = time.monotonic() + STATUS_BUDGET_SECONDS
        for row in folders:
            if not row["selectable"]:
                continue
            remaining = deadline - time.monotonic()
            if interrupted or remaining <= 0:
                row["error"] = "not_checked"
                continue
            try:
                sock = getattr(connection, "sock", None)
                if sock is not None:
                    sock.settimeout(max(0.1, min(5.0, remaining)))
                status, response = connection.status(_folder_arg(row["name"]), "(" + " ".join(_STATUS_FIELDS) + ")")
            except Exception:
                # A timed-out or broken connection must not be used for further commands.
                row["error"] = "connection_interrupted"
                interrupted = True
                continue
            if status != "OK":
                row["error"] = "status_rejected"
                continue
            try:
                row["counts"] = _parse_status(response, row["name"])
            except (UnicodeError, ValueError):
                row["error"] = "invalid_status"
        checked = [row for row in folders if row["counts"] is not None]
        selectable = sum(row["selectable"] for row in folders)
        return {"folders": folders, "selectable": selectable, "checked": len(checked),
                "complete": len(checked) == selectable,
                "messages": sum(row["counts"]["messages"] for row in checked)}
    finally:
        _close_inventory_connection(connection, interrupted=interrupted)


def compare_inventories(source: dict, target: dict | None = None) -> dict:
    """Compare counts; only exact names or unique advertised roles are suggestions."""
    destinations = [row for row in (target or {}).get("folders", []) if row["selectable"]]
    sources = [row for row in source["folders"] if row["selectable"]]
    source_roles = Counter(row["role"] for row in sources if row["role"])
    target_roles = Counter(row["role"] for row in destinations if row["role"])
    # Reserve every exact destination first, so a role suggestion never
    # consumes a destination that also belongs to an exact source match.
    exact = {_identity(row["name"]): row for row in destinations}
    reserved = {_identity(row["name"]) for row in sources if _identity(row["name"]) in exact}
    used = set()
    rows = []
    for row in sources:
        name = _identity(row["name"])
        match = exact.get(name)
        method = "exact" if match else "missing"
        if target is None:
            method = "source_only"
        elif match is None and row["role"] and source_roles[row["role"]] == 1 and target_roles[row["role"]] == 1:
            candidate = next(item for item in destinations if item["role"] == row["role"])
            if _identity(candidate["name"]) not in reserved | used:
                match = candidate
                method = "special_use_suggestion"
        if match:
            used.add(_identity(match["name"]))
        source_counts = row["counts"]
        target_counts = match["counts"] if match else None
        rows.append({"source": row["name"], "target": match["name"] if match else None, "mapping": method,
                     "source_counts": source_counts, "target_counts": target_counts,
                     "source_error": row["error"], "target_error": match["error"] if match else "",
                     "difference": target_counts["messages"] - source_counts["messages"]
                     if source_counts is not None and target_counts is not None else None})
    return {"source": source, "target": target, "rows": rows,
            "target_only": [row["name"] for row in destinations if _identity(row["name"]) not in used],
            "content_verified": False}

"""Private editing ZIP for one exact invoice draft revision."""
from __future__ import annotations

import io
import json
import zipfile
import zlib

from .invoice_draft_exchange import MAX_BYTES, MAX_LINES, export_draft, read_exchange

EDITABLE_MEMBER = "Rechnungsentwurf.json"
MAX_UPLOAD_BYTES = MAX_BYTES + 16 * 1024


def draft_exchange_bytes(row: dict) -> bytes:
    if len(row["lines"]) > MAX_LINES:
        raise ValueError("too many lines")
    data = json.dumps(export_draft(row), ensure_ascii=False, indent=2).encode("utf-8")
    read_exchange(data)
    return data


def write_internal_package(row: dict) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr(zipfile.ZipInfo(EDITABLE_MEMBER), draft_exchange_bytes(row))
    return buffer.getvalue()


def read_internal_exchange(raw: bytes) -> dict:
    if len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("too large")
    if not raw.startswith(b"PK\x03\x04"):
        return read_exchange(raw)
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            members = archive.infolist()
            if len(members) != 1:
                raise ValueError("exactly one editable file is required")
            member = members[0]
            if (member.filename != EDITABLE_MEMBER or member.flag_bits & 1
                    or not 1 <= member.file_size <= MAX_BYTES
                    or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise ValueError("invalid editable member")
            with archive.open(member) as source:
                editable = source.read(MAX_BYTES + 1)
            if len(editable) != member.file_size:
                raise ValueError("invalid editable size")
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error, EOFError) as exc:
        raise ValueError("invalid editing package") from exc
    return read_exchange(editable)

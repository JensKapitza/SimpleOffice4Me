"""Bounded inspection of a user-selected Amazon order ZIP; never extract to disk."""
from __future__ import annotations

import hashlib
from pathlib import PurePosixPath
import re
import stat
import struct
import time
import zipfile

from .finance_amazon_preview import (
    AmazonPreviewError, Order, OrderPreview, match_pdf_text, parse_orders, parse_physical_orders,
)

# These are decompression/processing budgets, not the configurable HTTP upload cap.
MAX_ENTRIES = 10000
MAX_CENTRAL_BYTES = 16 * 1024 * 1024
MAX_ORDER_BYTES = 32 * 1024 * 1024
MAX_ORDER_FILES = 32
MAX_ORDER_ROWS = 100000
MAX_PDF_BYTES = 16 * 1024 * 1024
MAX_PDF_FILES = 100
MAX_PDF_SECONDS = 60
MAX_SELECTED_BYTES = 128 * 1024 * 1024
_ORDER_CSV = re.compile(r"(?:retail[._-])?order[._ -]?history(?:[._-][0-9]+)?\.csv|orders(?:[._-][0-9]+)?\.csv", re.I)
_ORDER_JSON = re.compile(r"physical[._ -]?orders(?:[._-][0-9]+)?\.json", re.I)
_INVOICE = re.compile(r"(?:^|[._ -])(?:invoice|invoices|rechnung|rechnungen|credit[._ -]?note|gutschrift)(?:$|[._ -])", re.I)


def _central_directory_budget(stream):
    """Bound ZIP central-directory memory before ZipFile constructs ZipInfo entries."""
    stream.seek(0, 2)
    length = stream.tell()
    stream.seek(max(0, length - 65557))
    tail = stream.read(65557)
    offset = tail.rfind(b"PK\x05\x06")
    if offset < 0 or len(tail) - offset < 22:
        raise AmazonPreviewError("zip_format")
    disk, cd_disk, local, count, size, start, comment = struct.unpack_from("<4H2LH", tail, offset + 4)
    if disk or cd_disk or local != count or len(tail) - offset != 22 + comment:
        raise AmazonPreviewError("zip_format")
    eocd = length - len(tail) + offset
    directory_end = eocd
    zip64 = False
    # ZIP64 may supply the actual directory size/count even when EOCD is saturated.
    if eocd >= 20:
        stream.seek(eocd - 20)
        locator = stream.read(20)
        if locator.startswith(b"PK\x06\x07"):
            zip64 = True
            _, locator_disk, record_offset, disks = struct.unpack("<4sLQL", locator)
            if locator_disk or disks != 1 or record_offset + 56 != eocd - 20:
                raise AmazonPreviewError("zip_format")
            stream.seek(record_offset)
            record = stream.read(56)
            if len(record) != 56 or not record.startswith(b"PK\x06\x06"):
                raise AmazonPreviewError("zip_format")
            _, record_size, _, _, disk, cd_disk, local64, count64, size64, start64 = struct.unpack("<4sQ2H2L4Q", record)
            if (record_size != 44 or disk or cd_disk or local64 != count64
                    or count not in {0xffff, count64} or size not in {0xffffffff, size64}
                    or start not in {0xffffffff, start64}):
                raise AmazonPreviewError("zip_format")
            count, size, start = count64, size64, start64
            directory_end = record_offset
    if not zip64 and (count == 0xffff or size == 0xffffffff or start == 0xffffffff):
        raise AmazonPreviewError("zip_format")
    if count > MAX_ENTRIES or size > MAX_CENTRAL_BYTES:
        raise AmazonPreviewError("zip_budget")
    if start + size > directory_end:
        raise AmazonPreviewError("zip_format")
    stream.seek(0)
    return count


def _member_kind(info, seen):
    name = info.orig_filename
    if (not name or len(name) > 512 or name.startswith("/") or "\\" in name
            or ":" in name or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise AmazonPreviewError("zip_path")
    segments = name.rstrip("/").split("/")
    if any(part in {"", ".", ".."} for part in segments):
        raise AmazonPreviewError("zip_path")
    mode = stat.S_IFMT(info.external_attr >> 16)
    if mode not in {0, stat.S_IFREG, stat.S_IFDIR} or (mode == stat.S_IFDIR and not info.is_dir()):
        raise AmazonPreviewError("zip_path")
    key = "/".join(segments).casefold()
    if key in seen:
        raise AmazonPreviewError("zip_path")
    seen.add(key)
    if info.is_dir():
        return ""
    basename = PurePosixPath(name).name
    if _ORDER_CSV.fullmatch(basename):
        return "csv"
    if _ORDER_JSON.fullmatch(basename):
        return "json"
    if basename.lower().endswith(".pdf") and any(_INVOICE.search(part) for part in segments):
        return "pdf"
    return ""


def _read_member(archive, info, limit):
    if info.flag_bits & 1:
        raise AmazonPreviewError("zip_encrypted")
    if info.compress_type not in {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}:
        raise AmazonPreviewError("zip_format")
    if info.file_size < 0 or info.file_size > limit:
        raise AmazonPreviewError("zip_budget")
    with archive.open(info, "r") as member:
        payload = member.read(limit + 1)
    if len(payload) > limit or len(payload) != info.file_size:
        raise AmazonPreviewError("zip_budget")
    return payload


def _combine_orders(archive, orders):
    grouped = {}
    unknown = total = 0
    seen = set()
    for info, kind in orders:
        payload = _read_member(archive, info, MAX_ORDER_BYTES)
        digest = hashlib.sha256(payload).digest()
        if digest in seen:
            continue
        seen.add(digest)
        parser = parse_physical_orders if kind == "json" else parse_orders
        preview = parser(payload, maximum=MAX_ORDER_BYTES, max_rows=MAX_ORDER_ROWS)
        unknown += preview.unknown_rows
        total += preview.unknown_rows
        for order in preview.orders:
            days, rows, sources = grouped.get(order.id, (set(), 0, []))
            days.add(order.day)
            sources.append((info.filename, order.rows))
            grouped[order.id] = (days, rows + order.rows, sources)
            total += order.rows
        if total > MAX_ORDER_ROWS:
            raise AmazonPreviewError("zip_budget")
    return OrderPreview(tuple(
        Order(identifier, next(iter(days)) if len(days) == 1 else "", count, tuple(sources))
        for identifier, (days, count, sources) in grouped.items()
    ), unknown)


def _matched_pdfs(archive, pdfs, known, pdf_text):
    documents = []
    matched = skipped = 0
    sources = {}
    seen = set()
    deadline = time.monotonic() + MAX_PDF_SECONDS
    for number, info in enumerate(pdfs, 1):
        if time.monotonic() > deadline:
            raise AmazonPreviewError("zip_budget")
        payload = _read_member(archive, info, MAX_PDF_BYTES)
        digest = hashlib.sha256(payload).digest()
        if digest in seen:
            state, ref, kind = "duplicate", "", "unknown"
        else:
            seen.add(digest)
            state, ref, kind = match_pdf_text(pdf_text(payload), known)
        if time.monotonic() > deadline:
            raise AmazonPreviewError("zip_budget")
        if state == "suggested":
            matched += 1
        else:
            skipped += 1
        # Unrelated order IDs are not exposed; the selected member remains a review item.
        documents.append((number, state, ref if ref in known else "", kind))
        sources[number] = info.filename
    return documents, matched, skipped, sources


def preview_amazon_zip(stream, pdf_text):
    """Read only allowlisted order members and invoice candidates into bounded buffers."""
    try:
        expected_count = _central_directory_budget(stream)
        with zipfile.ZipFile(stream, "r") as archive:
            members = archive.infolist()
            if len(members) != expected_count:
                raise AmazonPreviewError("zip_format")
            if len(members) > MAX_ENTRIES:
                raise AmazonPreviewError("zip_budget")
            seen = set()
            orders, pdfs = [], []
            for info in members:
                kind = _member_kind(info, seen)
                if kind in {"csv", "json"}:
                    orders.append((info, kind))
                elif kind == "pdf":
                    pdfs.append(info)
            if not orders:
                raise AmazonPreviewError("zip_orders_missing")
            if (len(orders) > MAX_ORDER_FILES or len(pdfs) > MAX_PDF_FILES
                    or sum(info.file_size for info, _ in orders) + sum(info.file_size for info in pdfs) > MAX_SELECTED_BYTES):
                raise AmazonPreviewError("zip_budget")
            # Ambiguous parallel CSV and JSON exports must not multiply source records.
            if len({kind for _, kind in orders}) != 1:
                raise AmazonPreviewError("zip_orders_ambiguous")
            preview = _combine_orders(archive, orders)
            documents, matched, skipped, sources = _matched_pdfs(archive, pdfs, {order.id for order in preview.orders}, pdf_text)
            return preview, documents, {"order_files": len(orders), "matched": matched, "skipped": skipped, "pdf_sources": sources,
                                        "ignored": len(members) - len(orders) - len(pdfs)}
    except AmazonPreviewError:
        raise
    except (OSError, EOFError, ValueError, RuntimeError, NotImplementedError, struct.error, zipfile.BadZipFile):
        raise AmazonPreviewError("zip_format") from None

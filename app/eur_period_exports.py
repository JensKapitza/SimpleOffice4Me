"""Owner-scoped period exports, with original bytes verified before download."""
from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import BinaryIO

from .eur_invoice_print import print_xml_invoice
from .eur_store import EurReceiptStore
from .safe_paths import safe_filename
from .v2.contracts import LogicalObjectId
from .v2.storage_runtime import result_or_raise, storage_for

MAX_RECEIPTS = 500
MAX_ORIGINALS_BYTES = 128 * 1024 * 1024
MAX_PRINT_PAGES = 100
MAX_PRINT_INPUT_BYTES = 16 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000


@dataclass(frozen=True)
class ReceiptPeriod:
    year: int
    month: int | None
    quarter: int | None
    basis: str

    @classmethod
    def from_values(cls, values) -> ReceiptPeriod:
        parts = [values.get(name, default) for name, default in (
            ("year", str(date.today().year)), ("month", ""), ("quarter", ""),
        )]
        if (hasattr(values, "getlist") and any(len(values.getlist(name)) > 1 for name in
                ("year", "month", "quarter", "period", "basis"))):
            raise ValueError("ambiguous receipt period")
        option = values.get("period", "")
        if option:
            if parts[1] or parts[2] or not re.fullmatch(r"(?:M[0-9]{1,2}|Q[1-4])", option):
                raise ValueError("ambiguous receipt period")
            parts[1 if option[0] == "M" else 2] = option[1:]
        if not re.fullmatch(r"[0-9]{4}", parts[0]) or any(
            part and not re.fullmatch(r"[0-9]{1,2}", part) for part in parts[1:]
        ):
            raise ValueError("invalid receipt period")
        year, month, quarter = (int(part) if part else None for part in parts)
        basis = values.get("basis", "receipt")
        if (year is None or not 2000 <= year <= 2100
                or month is not None and not 1 <= month <= 12
                or quarter is not None and not 1 <= quarter <= 4
                or month is not None and quarter is not None
                or basis not in ("receipt", "payment", "booking")):
            raise ValueError("invalid receipt period")
        return cls(year, month, quarter, basis)

    @property
    def label(self) -> str:
        value = f"{self.year}"
        if self.month is not None:
            value += f"-{self.month:02d}"
        if self.quarter is not None:
            value += f"-Q{self.quarter}"
        if self.basis == "payment":
            value += "-Zahlungsdatum"
        if self.basis == "booking":
            value += "-Bankbuchungsdatum"
        return value

    def query(self) -> dict[str, int | str]:
        query: dict[str, int | str] = {"year": self.year}
        if self.month is not None:
            query["month"] = self.month
        if self.quarter is not None:
            query["quarter"] = self.quarter
        if self.basis != "receipt":
            query["basis"] = self.basis
        return query

    def date_range(self) -> tuple[str, str]:
        first = self.month or ((self.quarter - 1) * 3 + 1 if self.quarter else 1)
        last = self.month or (self.quarter * 3 if self.quarter else 12)
        start = date(self.year, first, 1).isoformat()
        end = date(self.year, last, monthrange(self.year, last)[1]).isoformat()
        return start, end

    def select(self, rows: list[dict]) -> list[dict]:
        if self.basis == "booking":
            raise ValueError("confirmed allocations are required for booking-date selection")
        start, end = self.date_range()
        key = "receipt_date" if self.basis == "receipt" else "payment_date"
        return sorted(
            (row for row in rows if start <= row.get(key, "") <= end),
            key=lambda row: (row[key], row["receipt_date"], row["receipt_id"]),
        )


class ReceiptExportLimit(ValueError):
    """The selected period exceeds a safe packaging or printing limit."""


class VerifiedSink:
    """Bound provisional writes; nothing is returned until both hashes match."""

    def __init__(self, target: BinaryIO, limit: int):
        self.target, self.limit = target, limit
        self.size = 0
        self.digest = hashlib.sha256()

    def write(self, data: bytes) -> int:
        if len(data) + self.size > self.limit:
            raise ReceiptExportLimit("receipt export exceeds byte limit")
        count = self.target.write(data)
        if count != len(data):
            raise OSError("incomplete receipt export write")
        self.digest.update(data)
        self.size += count
        return count


def write_receipt_original(storage, row: dict, target: BinaryIO, limit: int) -> int:
    digest = row.get("document_sha256", "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("receipt is missing its original content hash")
    sink = VerifiedSink(target, limit)
    result = result_or_raise(storage.copy_verified_to(LogicalObjectId(row["document_id"]), sink))
    if result.size != sink.size or sink.digest.hexdigest() != digest:
        raise ValueError("receipt original does not match the recorded hash")
    return sink.size


def receipt_matches_csv(rows: list[dict]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(["Beleg-ID", "Buchungsdatum", "Zuordnung EUR", "Bankumsatz-ID"])
    for row in rows:
        writer.writerow([EurReceiptStore._csv_safe_text(row["source_id"]), row["booking_date"],
                         f"{row['allocated_cents'] // 100}.{row['allocated_cents'] % 100:02d}",
                         EurReceiptStore._csv_safe_text(row["transaction_id"])])
    return ("\ufeff" + output.getvalue()).encode("utf-8")


def _archive_selection_note(period: ReceiptPeriod | None) -> str:
    if period is None:
        return ("Dieses interne Paket enthält genau einen Beleg und alle zu ihm bestätigten "
                "Kontozuordnungen, auch über Periodengrenzen hinweg. Nicht zum Kundendownload.\n")
    return {
        "receipt": "Die Auswahl beruht auf dem Belegdatum.\n",
        "payment": "Die Auswahl beruht auf dem erfassten Zahlungsdatum.\n",
        "booking": "Die Auswahl beruht auf dem Bankbuchungsdatum je bestätigter Zuordnung.\n"
                   "Nur Zuordnungen dieses Zeitraums sind enthalten. Belegbeträge sind keine Periodensummen.\n",
    }[period.basis]


def write_archive(root: Path, actor: str, rows: list[dict], matches: list[dict],
                  period: ReceiptPeriod | None, target: BinaryIO, *, journal_rows: tuple = ()) -> None:
    if len(rows) + len(journal_rows) > MAX_RECEIPTS or (period is None and (len(rows) != 1 or journal_rows)):
        raise ReceiptExportLimit("invalid number of receipts")
    if period is None:
        row = rows[0]
        if row.get("owner") != actor or any(match.get("source_id") != row["receipt_id"] for match in matches):
            raise ValueError("unrelated receipt or bank assignment in single archive")
    storage, remaining = storage_for(root, actor), MAX_ORIGINALS_BYTES
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
        csv_name = f"EÜR-Belege-{period.label}.csv" if period is not None else "EÜR-Einzelbeleg.csv"
        archive.writestr(csv_name, EurReceiptStore.csv_bytes(rows))
        archive.writestr("Kontoabgleich.csv", receipt_matches_csv(matches))
        archive.writestr("Hinweise.txt", (
            "Unveränderte Dateien in Belege und Weitere Originale; Belegdateien.csv ordnet sie mit SHA-256 zu.\n"
            "Kontoabgleich.csv enthält nur bestätigte Zuordnungen zu eigenen Kontoumsätzen.\n"
            "Die Zuordnung ersetzt keine Buchung und ändert kein Zahlungsdatum.\n"
            + _archive_selection_note(period)
        ).encode("utf-8"))
        index_csv = io.StringIO(newline="")
        files = csv.writer(index_csv, delimiter=";")
        files.writerow(["Beleg-ID", "Dateirolle", "Datei im ZIP", "SHA-256"])
        regular_files = {}
        for index, row in enumerate(rows, start=1):
            originals = [("Belege", "Primär", row)]
            if row.get("alternate_document"):
                originals.append(("Weitere Originale", "Weitere Darstellung", row["alternate_document"]))
            for folder, role, original in originals:
                filename = safe_filename(original["document_name"], fallback="Beleg")
                # Counter prevents ZIP-name collisions even with equal sanitized filenames.
                name = f"{folder}/{row['receipt_date']}_{index:04d}_{filename}"
                with archive.open(name, "w") as member:
                    remaining -= write_receipt_original(storage, original, member, remaining)
                regular_files[original["document_id"]] = (name, original["document_sha256"])
                files.writerow([EurReceiptStore._csv_safe_text(row["receipt_id"]), role,
                                EurReceiptStore._csv_safe_text(name), original["document_sha256"]])
        archive.writestr("Belegdateien.csv", ("\ufeff" + index_csv.getvalue()).encode("utf-8"))
        if journal_rows:
            from .eur_journal_export import append_journal

            append_journal(archive, storage, journal_rows, remaining, regular_files)


def _run_print_tool(argv: list[str], deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ReceiptExportLimit("printing deadline exceeded")
    completed = subprocess.run(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, timeout=min(remaining, 15), check=False,
        env={**os.environ, "LC_ALL": "C"},
    )
    if completed.returncode:
        raise ValueError("PDF cannot be safely rendered")


def _render_pdf(source: Path, work: Path, pages_left: int, deadline: float) -> list[Path]:
    renderer = shutil.which("pdftoppm")
    if not renderer:
        raise RuntimeError("local Poppler renderer unavailable")
    prefix = work / "render"
    # Request a sentinel page so a document exceeding the limit cannot be
    # mistaken for a successful, silently truncated printout.
    _run_print_tool([renderer, "-f", "1", "-l", str(pages_left + 1), "-scale-to", "1800",
                     "-jpeg", "-jpegopt", "quality=90", str(source), str(prefix)], deadline)
    images = sorted(work.glob("render-*.jpg"), key=lambda path: int(path.stem.split("-")[-1]))
    if not 1 <= len(images) <= pages_left:
        raise ReceiptExportLimit("PDF page count is invalid or print limit exceeded")
    if any(int(path.stem.split("-")[-1]) != index for index, path in enumerate(images, start=1)):
        raise ValueError("PDF rendering produced an incomplete receipt")
    return images


def _print_image(path: Path, document) -> None:
    from PIL import Image, ImageOps
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader

    with Image.open(path, formats=["PNG", "JPEG"]) as image:
        if image.width * image.height > MAX_IMAGE_PIXELS or getattr(image, "n_frames", 1) != 1:
            raise ReceiptExportLimit("receipt image exceeds print limit")
        image = ImageOps.exif_transpose(image)
        image.thumbnail((1800, 1800))
        image = image.convert("RGB")
        image_bytes = io.BytesIO()
        image.save(image_bytes, format="JPEG", quality=92)
        page_width, page_height = A4
        scale = min((page_width - 40) / image.width, (page_height - 40) / image.height)
        width, height = image.width * scale, image.height * scale
        document.drawImage(ImageReader(image_bytes), (page_width - width) / 2,
                           (page_height - height) / 2, width, height)
        document.showPage()


def write_print_pdf(root: Path, actor: str, rows: list[dict], target: BinaryIO) -> None:
    """Render local originals to a separate passive PDF; never modify receipts."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen.canvas import Canvas

    if not rows or len(rows) > MAX_PRINT_PAGES:
        raise ReceiptExportLimit("no receipts or too many print pages")
    storage, pages_left = storage_for(root, actor), MAX_PRINT_PAGES
    deadline = time.monotonic() + 40
    document = Canvas(target, pagesize=A4, pageCompression=1)
    document.setTitle("EÜR-Belege – Stapeldruck")
    remaining = MAX_ORIGINALS_BYTES
    for row in rows:
        if pages_left == 0 or time.monotonic() > deadline:
            raise ReceiptExportLimit("print limit exceeded")
        with tempfile.TemporaryDirectory(prefix="simpleoffice-eur-print-") as directory:
            work = Path(directory)
            source = work / "receipt"
            with source.open("w+b") as output:
                alternate = row.get("alternate_document") or {}
                original = alternate if alternate.get("format") == "pdf" else row
                remaining -= write_receipt_original(storage, original, output, min(remaining, MAX_PRINT_INPUT_BYTES))
                output.seek(0)
                header = output.read(8)
            if header.startswith(b"%PDF-"):
                pages = _render_pdf(source, work, pages_left, deadline)
            elif header.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
                pages = [source]
            else:
                pages_left -= print_xml_invoice(source, document, pages_left, deadline)
                continue
            for image in pages:
                if time.monotonic() > deadline:
                    raise ReceiptExportLimit("printing deadline exceeded")
                _print_image(image, document)
            pages_left -= len(pages)
    document.save()

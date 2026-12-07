"""One physical customer ZIP, separate from internal invoice exchanges."""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import BinaryIO

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .business_document_generation import CONTROL_DIR, INVOICE_DIR, ZUGFERD_FILENAMES, _safe_filename
from .einvoice_release import MAX_ARCHIVED_PDF_BYTES, read_release_protocol
from .safe_paths import resolve_file_under
from .v2.materialize import materialize_verified_object

ISSUED_STATES = frozenset({"open", "partial", "paid", "overdue", "credited", "written_off"})
MAX_RELEASE_XML_BYTES = 2 * 1024 * 1024


def _check_invoice_pdf(path: Path) -> None:
    try:
        reader = PdfReader(str(path))
        names = [entry.name for entry in reader.attachment_list]
        if len(names) > 1 or any(name not in ZUGFERD_FILENAMES for name in names):
            raise ValueError("unexpected embedded attachments")
        associated = [item.get_object() for item in reader.root_object.get("/AF", [])]
        if len(associated) > 1 or any(str(item.get("/UF") or item.get("/F")) not in names for item in associated):
            raise ValueError("unexpected associated files")
        for page in reader.pages:
            if page.get("/AF"):
                raise ValueError("unexpected page-associated files")
            for annotation in page.get("/Annots", []):
                if annotation.get_object().get("/Subtype") == "/FileAttachment":
                    raise ValueError("unexpected file attachment annotation")
    except (PyPdfError, KeyError, TypeError) as exc:
        raise ValueError("invalid archived customer PDF") from exc


def _release_xml(root: Path, row: dict, pdf: Path) -> bytes | None:
    release = row.get("einvoice_release") or {}
    if not release.get("released_at"):
        return None
    artifacts = read_release_protocol(root, row["invoice_id"])["artifacts"]
    xml_entry, pdf_entry = artifacts["xrechnung_xml"], artifacts["archived_pdf"]
    filename = f"{row['invoice_id']}.xrechnung.xml"
    if (release.get("xml_file") != filename or xml_entry.get("file") != filename
            or pdf_entry.get("document_id") != row["document_id"]):
        raise ValueError("inconsistent invoice release")
    xml_path = resolve_file_under(root, str(Path(CONTROL_DIR) / INVOICE_DIR / filename))
    with xml_path.open("rb") as source:
        xml = source.read(MAX_RELEASE_XML_BYTES + 1)
    if not xml or len(xml) > MAX_RELEASE_XML_BYTES or len(xml) != xml_entry.get("bytes"):
        raise ValueError("invalid released XML size")
    with pdf.open("rb") as source:
        pdf_sha = hashlib.file_digest(source, "sha256").hexdigest()
    xml_sha = hashlib.sha256(xml).hexdigest()
    if not (pdf_sha == release.get("archived_pdf_sha256") == pdf_entry.get("sha256")
            and xml_sha == release.get("xrechnung_sha256") == xml_entry.get("sha256")):
        raise ValueError("inconsistent invoice release hashes")
    return xml


def customer_invoice_zip(root: Path, row: dict, actor: str) -> BinaryIO:
    if row.get("status") not in ISSUED_STATES or not row.get("document_id"):
        raise ValueError("invoice is not issued")
    name = _safe_filename(str(row["invoice_number"]))
    target = tempfile.TemporaryFile(mode="w+b")
    try:
        with materialize_verified_object(root, actor, row["document_id"], suffix=".pdf") as path:
            if path.stat().st_size > MAX_ARCHIVED_PDF_BYTES:
                raise ValueError("archived invoice PDF exceeds the size limit")
            _check_invoice_pdf(path)
            xml = _release_xml(root, row, path)
            # Fixed member types; never use uploaded names, notes, or metadata.
            # Use explicit timestamps rather than exposing storage file dates.
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as archive:
                with path.open("rb") as source, archive.open(zipfile.ZipInfo(f"Rechnung-{name}.pdf"), "w") as member:
                    shutil.copyfileobj(source, member, length=1024 * 1024)
                if xml is not None:
                    archive.writestr(zipfile.ZipInfo(f"XRechnung-{name}.xml"), xml)
        target.seek(0)
        return target
    except BaseException:
        target.close()
        raise

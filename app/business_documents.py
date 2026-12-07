"""CRM links, storage and HTTP routes for business documents.

Generation, invoice calculation and ZUGFeRD/PDF helpers live in
``business_document_generation``. Existing imports from this module remain
compatible.
"""
from __future__ import annotations

import re
import sqlite3
from flask import Blueprint, g, has_request_context
from werkzeug.exceptions import Conflict

from .access_control import has_feature
from .business_document_generation import *  # noqa: F401,F403
from .business_customer_documents import (
    invoice_seller_snapshot,
    letter_customer_context,
    preferred_bank_account_id,
    preferred_template_id,
    validate_invoice_seller_iban,
)
from .business_document_preferences import company_bank_accounts
from .business_template_editor import register_template_editor_routes
from .business_template_dispatch import (
    business_template as _business_template,
    business_template_choices as _business_template_choices,
    render_invoice_with_template as _render_invoice_with_template,
    render_letter_with_template as _render_letter_with_template,
)
from .einvoice_snapshot import freeze_snapshot, raise_for_einvoice_fields, stamp_einvoice_snapshot
from .invoice_addresses import parse_free_text_invoice_address as _parse_free_text_invoice_address
from .invoice_access import _managed_invoice  # noqa: F401 (re-exported facade for invoice_relation_routes)
from .invoice_display import _display_invoice
from .invoice_draft_exchange import DraftExchangeGuard
from .invoice_overview_routes import register_invoice_overview_routes
from .invoice_relations import (
    INVOICE_RELATION_TYPES,
    INVOICE_RELATION_TYPES_EN,
    invoice_reference_candidates,
    invoice_relationship_context,
)
from .invoice_relation_routes import (
    add_invoice_annotation,
    add_invoice_relationship,
    register_invoice_relation_routes,
    remove_invoice_relationship,
    revise_invoice_annotation,
)
from .safe_paths import resolve_file_under
from .v2.materialize import materialize_verified_object
from .v2.contracts import LogicalObjectId
from .v2.storage_runtime import result_or_raise, storage_for

bp = Blueprint("business_documents", __name__, url_prefix="/documents/business")
register_invoice_relation_routes(bp)
register_template_editor_routes(bp, root_provider=_root, actor_provider=_actor, business_settings_provider=business_settings, business_settings_saver=save_business_settings)

class InvoiceFinalizationError(RuntimeError):
    """Safe caller-facing failure; the original exception text may contain secrets."""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__("Rechnungsfinalisierung fehlgeschlagen. Bitte Serverprotokoll prüfen.")

def _mirror_invoice_relation_event(root: Path, actor: str, invoice_id: str, action: str, details: dict[str, Any]) -> bool:
    try:
        DocumentStore(root).history.record(action, actor, "invoice", invoice_id, details)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        current_app.logger.warning(
            "Invoice sidecar audit mirror failed for %s (%s)", action, type(exc).__name__
        )
        return False
    return True

def _v3_finance_enabled(root: Path) -> bool:
    from .v3_capabilities import enabled
    return enabled("v3.finance", root=root)

def _v3_finance_sync(root: Path, row: dict[str, Any], actor: str) -> None:
    if not _v3_finance_enabled(root):
        return
    from .v3_finance import track_invoice_best_effort
    track_invoice_best_effort(root, row, actor)

def _link_path(root: Path) -> Path:
    path=root/CONTROL_DIR/LINK_FILE; path.parent.mkdir(parents=True,exist_ok=True); return path

def contact_links(root: Path, contact_id: str) -> list[dict[str, Any]]:
    rows=_read_json(_link_path(root),{"links":[]}).get("links",[]); return sorted((row for row in rows if row.get("contact_id")==contact_id),key=lambda row:row.get("created_at",""),reverse=True)

def _customer_document_rows(root: Path, contact_id: str, invoice_rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Resolve only authoritative customer/document relations, without name guessing."""
    store = DocumentStore(root)
    linked: dict[str, dict[str, Any]] = {}
    for link in contact_links(root, contact_id):
        document_id = str(link.get("document_id", "")).strip()
        if not document_id:
            continue
        entry = linked.setdefault(document_id, {"document_id": document_id, "links": [], "invoice_ids": []})
        entry["links"].append(link)
    for row in invoice_rows if invoice_rows is not None else invoices(root):
        if row.get("contact_id") != contact_id:
            continue
        document_id = str(row.get("document_id", "")).strip()
        if document_id:
            entry = linked.setdefault(document_id, {"document_id": document_id, "links": [], "invoice_ids": []})
            entry["invoice_ids"].append(str(row.get("invoice_id", "")))
    result: list[dict[str, Any]] = []
    for document_id, relation in linked.items():
        try:
            document = store.get_document(document_id)
        except ValueError:
            result.append({**relation, "available": False, "error": "document_metadata_missing"})
            continue
        try:
            path = resolve_file_under(root, document.get("last_path", ""))
            safe = True
        except (OSError, ValueError):
            path = None
            safe = False
        result.append({**relation, "document": document, "path": path,
                       "filename": Path(str(document.get("last_path", ""))).name,
                       "available": safe,
                       **({} if safe else {"error": "document_file_missing_or_unsafe"})})
    return sorted(result, key=lambda item: str(item.get("document", {}).get("last_seen_at", "")), reverse=True)

def _document_provenance(document: dict[str, Any]) -> dict[str, Any]:
    attributes = document.get("attributes", {}) if isinstance(document.get("attributes"), dict) else {}
    origin_keys = {
        "attachment_origin", "copied_from", "email_origin", "import_origin",
        "mail_origin", "source", "webdav_origin",
    }
    origins = {
        key: value for key, value in attributes.items()
        if key in origin_keys or key.endswith("_origin")
    }
    return {
        "first_seen_at": document.get("first_seen_at", ""),
        "last_seen_at": document.get("last_seen_at", ""),
        "current_storage_path": document.get("last_path", ""),
        "location_history": document.get("location_history", []),
        "content_history": document.get("content_history", []),
        "origins": origins,
        "malware_scan": attributes.get("malware_scan", {}),
    }

def _archive_member_name(document: dict[str, Any], used: set[str]) -> str:
    original = Path(str(document.get("last_path", "document"))).name
    stem = _safe_filename(Path(original).stem) or "document"
    suffix = Path(original).suffix.lower()[:20]
    candidate = f"documents/{stem}{suffix}"
    if candidate in used:
        candidate = f"documents/{stem}-{str(document.get('document_id', ''))[:8]}{suffix}"
    counter = 2
    unique = candidate
    while unique in used:
        unique = f"documents/{stem}-{counter}{suffix}"
        counter += 1
    used.add(unique)
    return unique

def _write_verified_archive_member(root: Path, actor: str, document_id: str, archive, member_name: str) -> tuple[str, int]:
    """Verify before opening a ZIP member; never archive projection content."""
    digest = hashlib.sha256()
    size = 0
    with materialize_verified_object(root, actor, document_id) as path:
        with path.open("rb") as source, archive.open(member_name, "w", force_zip64=True) as destination:
            while chunk := source.read(1024 * 1024):
                destination.write(chunk)
                digest.update(chunk)
                size += len(chunk)
    return digest.hexdigest(), size

def customer_document_archive(root: Path, contact: dict[str, Any], actor: str) -> tuple[BinaryIO, dict[str, Any]]:
    """Build an auditable customer archive with files, provenance and history."""
    contact_id = str(contact["contact_id"])
    store = DocumentStore(root)
    invoice_rows = [row for row in invoices(root) if row.get("contact_id") == contact_id]
    document_rows = _customer_document_rows(root, contact_id, invoice_rows)
    if not document_rows and not invoice_rows:
        raise ValueError("customer archive is empty")
    export_id, exported_at = str(uuid.uuid4()), utc_now()
    manifest_documents: list[dict[str, Any]] = []
    used_names: set[str] = set()
    document_ids = {str(row["document_id"]) for row in document_rows}
    document_logbooks = {document_id: [] for document_id in document_ids}
    for event in store.logbook():
        if event.get("source") == "revision":
            related_document_id = str(event.get("key", ""))
        else:
            related_document_id = str(event.get("document_id") or event.get("source_document_id") or "")
        if related_document_id in document_logbooks:
            document_logbooks[related_document_id].append(event)
    target = tempfile.TemporaryFile(mode="w+b")
    try:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            for row in document_rows:
                document = row.get("document", {})
                record: dict[str, Any] = {
                    "document_id": row["document_id"],
                    "available": bool(row.get("available")),
                    "relations": row.get("links", []),
                    "invoice_ids": sorted(set(row.get("invoice_ids", []))),
                }
                if not document:
                    record["error"] = row.get("error", "document_unavailable")
                    manifest_documents.append(record)
                    continue
                member_name = _archive_member_name(document, used_names)
                try:
                    actual_sha256, size = _write_verified_archive_member(root, actor, row["document_id"], archive, member_name)
                except FileNotFoundError:
                    record.update(available=False, error="document_file_missing_or_unsafe")
                    manifest_documents.append(record)
                    continue
                record.update({
                    "available": True,
                    "archive_path": member_name,
                    "filename": Path(str(document.get("last_path", ""))).name,
                    "size": size,
                    "sha256": actual_sha256,
                    "stored_sha256": document.get("sha256", ""),
                    "hash_matches_metadata": actual_sha256 == document.get("sha256"),
                    "state": document.get("state", ""),
                    "tags": document.get("tags", []),
                    "provenance": _document_provenance(document),
                })
                archive.writestr(
                    f"audit/documents/{row['document_id']}.json",
                    json.dumps(document_logbooks[row["document_id"]], ensure_ascii=False, indent=2) + "\n",
                )
                manifest_documents.append(record)

            export_record = {
                "export_id": export_id,
                "action": "customer_document_archive_exported",
                "exported_at": exported_at,
                "exported_by": actor,
                "contact_id": contact_id,
                "customer_name": contact.get("fields", {}).get("display_name", ""),
                "document_count": sum(1 for row in manifest_documents if row.get("available")),
                "unavailable_document_count": sum(1 for row in manifest_documents if not row.get("available")),
                "invoice_count": len(invoice_rows),
            }
            manifest = {
                "format": "SimpleOffice4Me customer document archive",
                "format_version": 1,
                "customer": {"contact_id": contact_id, "display_name": export_record["customer_name"]},
                "export": export_record,
                "scope": "Explicit customer-document links and invoices linked by contact_id; no name-based inference.",
                "documents": manifest_documents,
                "invoices": invoice_rows,
            }
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
            archive.writestr("audit/export.json", json.dumps(export_record, ensure_ascii=False, indent=2) + "\n")
            archive.writestr("invoices/invoices.json", json.dumps(invoice_rows, ensure_ascii=False, indent=2) + "\n")
            archive.writestr("README.txt", (
                "KUNDENAKTE / CUSTOMER DOCUMENT ARCHIVE\n\n"
                "manifest.json enthält die Dokumentliste, SHA-256-Prüfsummen, Verknüpfungen und Herkunftsnachweise.\n"
                "audit/ enthält den protokollierten Export und die Historie jedes enthaltenen Dokuments.\n"
                "invoices/invoices.json enthält die gespeicherten Rechnungsdatensätze.\n"
                "Dokumente werden nur über explizite Kontaktverknüpfungen oder eine eindeutige contact_id der Rechnung zugeordnet.\n\n"
                "manifest.json contains the document list, SHA-256 checksums, relations and provenance.\n"
                "audit/ contains the recorded export and each included document's audit history.\n"
                "invoices/invoices.json contains the stored invoice records.\n"
                "Documents are included only through explicit contact links or an invoice's authoritative contact_id.\n"
            ))
        revision = store.history.record(
            "customer_document_archive_exported", actor, "customer-exports", export_id,
            {**export_record, "document_ids": [row["document_id"] for row in manifest_documents],
             "invoice_ids": [str(row.get("invoice_id", "")) for row in invoice_rows]},
        )
        export_record["audit_revision"] = revision
        target.seek(0)
        return target, export_record
    except Exception:
        target.close()
        raise

def attach_contact_document(root: Path, contact_id: str, document_id: str, actor: str, *, relation: str="correspondence", metadata: dict[str,Any]|None=None) -> dict[str,Any]:
    path=_link_path(root)
    with exclusive_file_lock(path.with_suffix(".lock")):
        payload=_read_json(path,{"links":[]}); existing=next((row for row in payload.get("links",[]) if row.get("contact_id")==contact_id and row.get("document_id")==document_id),None)
        if existing:return existing
        row={"link_id":str(uuid.uuid4()),"contact_id":contact_id,"document_id":document_id,"relation":relation,"metadata":metadata or {},"created_at":utc_now(),"created_by":actor}; payload.setdefault("links",[]).append(row); atomic_json_write(path,payload)
    DocumentStore(root).history.record("contact_document_attached",actor,"contacts",contact_id,row); return row

def _xml_values(root: ET.Element) -> dict[str,list[str]]:
    values:dict[str,list[str]]={}
    for element in root.iter():
        local=element.tag.rsplit("}",1)[-1]; value=(element.text or "").strip()
        if value:values.setdefault(local,[]).append(value)
    return values

def inspect_zugferd_pdf(path: Path) -> dict[str,Any]:
    result={"detected":False,"xml_filename":"","profile":"","invoice_id":"","issue_date":"","currency":"","seller":"","buyer":"","grand_total":"","tax_total":"","due_payable":"","raw_xml":"","validation":"not_validated"}
    try:reader=PdfReader(path)
    except Exception:return result
    try:attachments=dict(reader.attachments)
    except Exception:attachments={}
    for filename,payloads in attachments.items():
        if str(filename).casefold() not in ZUGFERD_FILENAMES:continue
        payload=payloads[0] if isinstance(payloads,list) and payloads else payloads
        if not isinstance(payload,(bytes,bytearray)):continue
        try:text=bytes(payload).decode("utf-8"); xml_root=DefusedElementTree.fromstring(text)
        except (UnicodeDecodeError,ET.ParseError,DefusedXmlException):continue
        values=_xml_values(xml_root); result.update({"detected":True,"xml_filename":str(filename),"raw_xml":text,"invoice_id":(values.get("ID") or [""])[0],"issue_date":(values.get("DateTimeString") or [""])[0],"currency":(values.get("InvoiceCurrencyCode") or [""])[0],"grand_total":(values.get("GrandTotalAmount") or [""])[0],"tax_total":(values.get("TaxTotalAmount") or [""])[0],"due_payable":(values.get("DuePayableAmount") or [""])[0]}); names=values.get("Name",[])
        if names:result["seller"]=names[0]
        if len(names)>1:result["buyer"]=names[1]
        result["profile"]=ZUGFERD_PROFILE; break
    return result

def _inspect_stored_zugferd_pdf(root: Path, document_id: str, actor: str) -> dict[str, Any]:
    """Inspect verified authoritative bytes without trusting the legacy projection."""
    with materialize_verified_object(root, actor, document_id, suffix=".pdf") as path:
        return inspect_zugferd_pdf(path)

def _invoice_row_from_form(root: Path, contact_id: str, form, actor: str, existing: dict[str, Any] | None = None) -> dict[str, Any]:
    address_mode = str(form.get("address_mode", "existing")).strip()
    if address_mode not in {"existing", "manual", "free_text"}:
        raise ValueError("Ungültiger Rechnungsadressmodus.")
    contacts=ContactStore(root); contact=contacts.get(contact_id,actor)
    if not contacts.can_manage_contact(contact,actor):raise PermissionError
    crm=ContactCRMStore(root).record(contact_id); selected=form.get("address",""); label,candidates=address_labels(contact,crm,selected); candidate=next((item for item in candidates if item["label"]==label),None)
    if address_mode == "manual":
        street = str(form.get("billing_street", "")).strip()
        postal = str(form.get("billing_postal", "")).strip()
        city = str(form.get("billing_city", "")).strip()
        country = str(form.get("billing_country", "DE")).strip().upper() or "DE"
        if not street or not postal or not city:
            raise ValueError("Für eine manuelle Rechnungsadresse sind Straße, PLZ und Ort erforderlich.")
        if not re.fullmatch(r"[A-Z]{2}", country):
            raise ValueError("Das Land muss als zweistelliger ISO-Code angegeben werden.")
        if any(len(value) > 250 for value in (street, postal, city)):
            raise ValueError("Die Rechnungsadresse enthält zu lange Felder.")
        label = "\n".join((street, f"{postal} {city}", country))
        candidate = {"id": "", "label": label, "street": street, "postal": postal, "city": city, "country": country}
    if address_mode == "free_text":
        candidate = _parse_free_text_invoice_address(
            form.get("billing_free_text", ""),
            default_country=str((candidate or {}).get("country", "DE")),
        )
        label = candidate["label"]
    if address_mode == "existing":
        candidate = next((item for item in candidates if item["id"] == selected), None)
        if candidate is None:
            raise ValueError("Bitte eine gültige gespeicherte Rechnungsadresse auswählen.")
        label = candidate["label"]
    if not candidate:raise ValueError("billing address is required")
    settings=business_settings(root); invoice_choices=_business_template_choices(root,"invoice"); template_id=preferred_template_id(crm,"invoice",invoice_choices,explicit_id=form.get("template_id",""),existing_id=(existing or {}).get("template_id","")); bank_account_id=preferred_bank_account_id(settings,crm,explicit_id=form.get("bank_account_id",""),existing_id=(existing or {}).get("seller",{}).get("bank_account_id","")); seller=invoice_seller_snapshot(settings,bank_account_id)
    for required in ("seller_name","seller_street","seller_postal","seller_city"):
        if not settings.get(required):raise ValueError("invoice issuer data is incomplete; configure business document settings first")
    lines=_build_invoice_lines(root,form); totals=_invoice_totals(lines); issue_text=form.get("issue_date","") or date.today().isoformat(); service_text=form.get("service_date","") or issue_text
    try:issue=date.fromisoformat(issue_text); service=date.fromisoformat(service_text)
    except ValueError as exc:raise ValueError("invoice/service date must be valid ISO dates") from exc
    try:days=int(form.get("payment_days",crm.get("payment_days") or settings.get("default_payment_days","14")) or 0)
    except ValueError as exc:raise ValueError("payment days must be an integer") from exc
    due=issue+timedelta(days=max(0,days)); invoice_id=str(existing.get("invoice_id")) if existing else str(uuid.uuid4()); fields=contact.get("fields",{}); contact_names=_recipient_names(contact)
    recipient_type=str(form.get("recipient_type") or ("company" if fields.get("company") else "private")).strip().casefold()
    if recipient_type not in {"private","company"}: raise ValueError("recipient type must be private or company")
    company=str(form.get("recipient_company","")).strip(); person=str(form.get("recipient_contact","")).strip()
    if recipient_type == "private" and not person: raise ValueError("a private invoice requires a recipient name")
    if recipient_type == "company" and not company: raise ValueError("a company invoice requires a company name")
    known_names={str(value).strip().casefold() for value in (*contact_names,fields.get("display_name",""),fields.get("company","")) if str(value).strip()}
    address_lines=[line.strip() for line in label.splitlines() if line.strip() and line.strip().casefold() not in known_names]
    recipient_lines=[person] if recipient_type == "private" else [company,*([person] if person else [])]
    buyer_label="\n".join(recipient_lines+address_lines); buyer_name=person if recipient_type == "private" else company
    now=utc_now(); row={"invoice_id":invoice_id,"invoice_number":existing.get("invoice_number") if existing else _draft_invoice_number(root,issue),"contact_id":contact_id,"issue_date":issue.isoformat(),"service_date":service.isoformat(),"service_period":{"from":str(form.get("service_date_from", "") or "").strip(),"to":str(form.get("service_date_to", "") or "").strip()},"due_date":due.isoformat(),"currency":str(form.get("currency") or crm.get("currency") or settings.get("currency") or "EUR").upper()[:3],"payment_terms":str(form.get("payment_terms") or crm.get("payment_terms") or settings.get("payment_terms") or "").strip(),"buyer_reference":str(form.get("buyer_reference", "") or "").strip()[:100],"order_reference":str(form.get("order_reference", "") or "").strip()[:100],"contract_reference":str(form.get("contract_reference", "") or "").strip()[:100],"ledger_account":str(form.get("ledger_account", "") or "").strip()[:20],"seller":seller,"buyer":{"name":buyer_name,"label":buyer_label,"address_mode":address_mode,"free_text":label if address_mode == "free_text" else "","recipient_type":recipient_type,"company":company if recipient_type == "company" else "","contact_name":person,"address_id":candidate["id"],"street":candidate.get("street",label),"postal":candidate.get("postal","") ,"city":candidate.get("city","") ,"country":candidate.get("country") or "DE","vat_id":crm.get("vat_id",""),"tax_number":crm.get("tax_number",""),"electronic_address":{"scheme":str(form.get("buyer_ea_scheme", "") or "").strip(),"id":str(form.get("buyer_ea_id", "") or "").strip()[:100]}},"lines":lines,"totals":totals,"status":"draft","payments":[],"history":list(existing.get("history",[])) if existing else [],"template_id":template_id,"zugferd":{"version":ZUGFERD_VERSION,"profile":ZUGFERD_PROFILE,"status":"not_created"},"created_at":existing.get("created_at",now) if existing else now,"created_by":existing.get("created_by",actor) if existing else actor,"updated_at":now,"updated_by":actor}
    reference_invoice_id, reference_invoice_number = validated_invoice_reference(
        root, contact_id, form.get("reference_invoice_id", ""),
    )
    row["reference_invoice_id"] = reference_invoice_id
    row["reference_invoice_number"] = reference_invoice_number
    row["task_id"] = str(form.get("task_id", "")).strip()
    available_credit = max(Decimal("0"), Decimal(CustomerCreditLedger(root).account(contact_id, row["currency"])["balance"]))
    planned_credit = min(Decimal(totals["gross"]), available_credit).quantize(MONEY)
    row["settlement"] = {"customer_credit": f"{planned_credit:.2f}", "bank_due": f"{(Decimal(totals['gross']) - planned_credit).quantize(MONEY):.2f}"}
    tpl=_business_template(root,row["template_id"],"invoice"); row["template_id"]=tpl["template_id"]
    raise_for_einvoice_fields(row)
    row["history"].append({"type":"draft_updated" if existing else "draft_created","at":now,"actor":actor})
    return row
def save_invoice_draft(root: Path, contact_id: str, form, actor: str, invoice_id: str = "", *, exchange_guard: DraftExchangeGuard | None = None) -> dict[str, Any]:
    path = _invoice_store_path(root, invoice_id) if invoice_id else None
    lock_path = path.with_suffix(".lock") if path else root / CONTROL_DIR / INVOICE_DIR / ".create.lock"
    with exclusive_file_lock(lock_path):
        existing = invoice(root, invoice_id) if invoice_id else None
        if existing and (existing.get("status") != "draft" or existing.get("contact_id") != contact_id): raise ValueError("only a matching invoice draft can be edited")
        if existing and (str(form.get("draft_updated_at", "")) != str(existing.get("updated_at", "")) or (exchange_guard is not None and not exchange_guard.matches_base(existing))):
            raise Conflict(description="This invoice draft changed in another session. Reload it before saving.")
        row = _invoice_row_from_form(root, contact_id, form, actor, existing)
        if exchange_guard is not None:
            row = {**(existing or {}), **row}
            if not exchange_guard.matches_review(row):
                raise Conflict(description="The reviewed invoice values changed. Preview the import again.")
            try:
                _validate_project_sources(root, row, actor)
            except ValueError as exc:
                en = has_request_context() and g.get("language") == "en"
                raise Conflict(description=(
                    "A linked project item or billable appointment has changed. Check the draft in the invoice editor."
                    if en else "Eine verknüpfte Projektleistung oder ein Abrechnungstermin hat sich geändert. "
                               "Bitte die Position im Rechnungseditor prüfen."
                )) from exc
        atomic_json_write(_invoice_store_path(root,row["invoice_id"]),row)
        address_mode = str(form.get("address_mode", "")).strip()
        if address_mode == "manual" and form.get("save_billing_address") == "1":
            buyer = row["buyer"]
            components = {key: buyer[key] for key in ("street", "postal", "city", "country")}
            try:
                contacts = ContactStore(root)
                contact = contacts.get(contact_id, actor)
                matching = any(item.get("components", {}) == components for item in contact.get("addresses", []))
                if not matching:
                    contacts.add_address(contact_id, "Rechnungsadresse", buyer["label"], actor, components=components)
            except (OSError, ValueError) as exc:
                logger.warning("Invoice draft saved but contact address could not be linked: %s", type(exc).__name__)
    DocumentStore(root).history.record(
        "invoice_draft_saved",
        actor,
        "invoice",
        row["invoice_id"],
        {
            "contact_id": contact_id,
            "reference_invoice_id": row.get("reference_invoice_id", ""),
            "totals": row["totals"],
        },
    )
    return row
def _draft_watermark(pdf: bytes) -> bytes:
    reader=PdfReader(io.BytesIO(pdf)); writer=PdfWriter()
    for source in reader.pages:
        overlay=io.BytesIO(); c=canvas.Canvas(overlay,pagesize=A4); c.saveState(); c.setFillColor(colors.Color(.75,.1,.1,alpha=.18)); c.setFont("Helvetica-Bold",42); c.translate(A4[0]/2,A4[1]/2); c.rotate(35); c.drawCentredString(0,0,"ENTWURF / DRAFT"); c.setFont("Helvetica-Bold",12); c.drawCentredString(0,-18*mm,"KEINE RECHNUNG / NOT AN INVOICE"); c.restoreState(); c.save(); overlay.seek(0); writer.add_page(source); writer.pages[-1].merge_page(PdfReader(overlay).pages[0])
    target=io.BytesIO(); writer.write(target); return target.getvalue()

def draft_invoice_pdf(root: Path, row: dict[str, Any]) -> bytes:
    if row.get("status") != "draft": raise ValueError("invoice is not a draft")
    seller = row.get("seller") if isinstance(row.get("seller"), dict) else {}
    validate_invoice_seller_iban(
        seller.get("iban", ""),
        seller.get("bank_account_label", "Rechnungskonto"),
    )
    tpl=_business_template(root,row.get("template_id",""),"invoice"); visual=_render_invoice_with_template(root,tpl,row); return _draft_watermark(visual)

def finalize_invoice(root: Path, invoice_id: str, actor: str) -> tuple[dict[str,Any],dict[str,Any]]:
    path = _invoice_store_path(root, invoice_id)
    timings: dict[str, float] = {}
    started_total = time.perf_counter()
    def timed(step: str, operation):
        started = time.perf_counter()
        try: return operation()
        finally:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1); timings[step] = elapsed_ms
            log = logger.warning if elapsed_ms > 500 else logger.debug
            # Invoice identifiers can be linked to customer and financial data.
            # Keep operational timing useful without copying them into logs.
            log("invoice_finalization step=%s duration_ms=%.1f", step, elapsed_ms)
    with exclusive_file_lock(path.with_suffix(".lock"), blocking=False) as acquired, exclusive_file_lock(root / CONTROL_DIR / ".project-billing.lock"):
        if not acquired: raise ValueError("invoice finalization is already in progress")
        row = timed("invoice_load", lambda: invoice(root, invoice_id))
        if row.get("status") != "draft": raise ValueError("invoice is already finalized")
        seller = row.get("seller") if isinstance(row.get("seller"), dict) else {}
        validate_invoice_seller_iban(
            seller.get("iban", ""),
            seller.get("bank_account_label", "Rechnungskonto"),
        )
        buyer = row.get("buyer") or {}
        # Unstructured addresses are permitted for ordinary PDF invoices.
        # ZUGFeRD is attempted only when the buyer has structured address fields.
        structured_buyer = all(str(buyer.get(key, "")).strip() for key in ("street", "postal", "city", "country"))
        timed("contact_load", lambda: ContactStore(root).get(row["contact_id"], actor) if row.get("contact_id") else None)
        reference_id, reference_number = timed(
            "reference_invoice_validate",
            lambda: validated_invoice_reference(
                root, str(row.get("contact_id", "")),
                str(row.get("reference_invoice_id", "")),
            ),
        )
        row["reference_invoice_id"] = reference_id
        row["reference_invoice_number"] = reference_number
        timed("project_positions_load", lambda: _validate_project_sources(root, row, actor))
        timed("business_settings_load", lambda: business_settings(root))
        number = row.get("invoice_number", ""); number = timed("invoice_number_assign", lambda: _invoice_number(root)) if not number or number.startswith("DRAFT-") else number
        row["invoice_number"] = number; row["history"].append({"type": "number_assigned", "at": utc_now(), "actor": actor, "invoice_number": number})
        timed("einvoice_snapshot_write", lambda: stamp_einvoice_snapshot(root, row, actor))
        try:
            tpl = timed("template_load", lambda: _business_template(root, row["template_id"], "invoice"))
            visual = timed("template_pdf_render", lambda: _render_invoice_with_template(root, tpl, row))
            output_pdf = visual
            technical_status = "pdf_only"
            row["zugferd"]["status"] = "pdf_only"
            if structured_buyer:
                try:
                    pdfa, pdfa_details = timed("ghostscript_pdfa_convert", lambda: _pdfa3_convert_detailed(visual))
                    row["zugferd"].update({"pdfa_pipeline": pdfa_details["status"], "pdfa_details": pdfa_details})
                    xml = timed("zugferd_xml_generate", lambda: _cii_xml(row))
                    hybrid = timed("zugferd_xml_embed", lambda: embed_invoice_xml(pdfa, xml, "factur-x.xml"))
                    validation = timed("zugferd_validate", lambda: _validate_hybrid(hybrid, xml))
                    technical_status = _zugferd_status(str(pdfa_details["status"]), validation)
                    row["zugferd"].update({"validation": validation, "status": technical_status})
                    if technical_status == "validated":
                        output_pdf = hybrid
                    else:
                        row["zugferd"]["status"] = technical_status
                except (ValueError, RuntimeError, OSError, ImportError) as exc:
                    logger.warning("ZUGFeRD generation failed (error_type=%s)", type(exc).__name__)
                    row["zugferd"].update({
                        "status": "pdf_only",
                        "error": "Technische Validierung fehlgeschlagen; Einzelheiten stehen im Serverprotokoll.",
                    })
            document = timed("final_file_save_and_contact_link", lambda: _store_generated_pdf(root, row["contact_id"], f"Rechnung-{number}", output_pdf, actor, "invoice", tpl["template_id"], metadata={"invoice_id": invoice_id, "invoice_number": number, "invoice_total": row["totals"]["gross"], "invoice_currency": row["currency"], "zugferd_status": row["zugferd"]["status"], "zugferd_version": row.get("zugferd", {}).get("version", ZUGFERD_VERSION)}))
        except Exception as exc:
            error_type = type(exc).__name__
            logger.error("Invoice finalization failed (step=%s error_type=%s)",
                         next(reversed(timings), "unknown"), error_type)
            safe_error = "Rechnungsfinalisierung fehlgeschlagen. Bitte Serverprotokoll prüfen."
            row["status"] = "draft"; row["finalization_error"] = safe_error; row["finalization_timings_ms"] = timings; row["history"].append({"type": "finalization_failed", "at": utc_now(), "actor": actor, "error": safe_error, "error_type": error_type}); atomic_json_write(path, row); raise InvoiceFinalizationError(error_type) from None
        row.pop("finalization_error", None); row["document_id"] = document["document_id"]; row["status"] = "open"; row["history"].append({"type": "issued", "at": utc_now(), "actor": actor})
        timed("invoice_and_project_links_save", lambda: atomic_json_write(path, row)); timed("audit_history_save", lambda: DocumentStore(root).history.record("invoice_created", actor, "invoice", invoice_id, {"invoice_number": number, "contact_id": row["contact_id"], "document_id": document["document_id"], "totals": row["totals"], "zugferd": row["zugferd"]})); row["finalization_timings_ms"] = timings; atomic_json_write(path, row)
    if Decimal(row.get("settlement", {}).get("customer_credit", "0")) > 0: row = timed("customer_credit_apply", lambda: apply_available_customer_credit(root, invoice_id, actor))
    total_ms = round((time.perf_counter() - started_total) * 1000, 1); row["finalization_timings_ms"] = {**timings, "total": total_ms}; logger.info("invoice_finalization total_ms=%.1f status=%s timings=%s", total_ms, row["zugferd"]["status"], timings); return row, document

def _create_invoice(root: Path, contact_id: str, form, actor: str) -> tuple[dict[str,Any],dict[str,Any]]:
    draft=save_invoice_draft(root,contact_id,form,actor); return finalize_invoice(root,draft["invoice_id"],actor)

@bp.get("/templates")
@login_required
def template_manager():return render_template("documents/business_templates.html",templates=templates(_root()),is_admin=_is_admin(),business=business_settings(_root()),libreoffice=bool(shutil.which("libreoffice") or shutil.which("soffice")),ghostscript=bool(shutil.which("gs")),verapdf=bool(shutil.which("verapdf")))

@bp.get("/templates/din5008-guide.pdf")
@login_required
def din5008_template_guide(): return send_file(io.BytesIO(din5008_template_guide_pdf()), mimetype="application/pdf", as_attachment=True, download_name="SimpleOffice-DIN5008-Vorlagenmuster.pdf")

@bp.post("/templates")
@login_required
def upload_template():
    if not _is_admin():abort(403)
    upload=request.files.get("template")
    if upload is None:abort(400)
    try:save_template(_root(),upload,request.form.get("name",""),_actor());flash("Corporate-Design-Vorlage gespeichert.")
    except ValueError as exc:flash(str(exc))
    return redirect(url_for(".template_manager"))

@bp.post("/templates/settings")
@login_required
def update_business_settings():
    if not _is_admin():abort(403)
    try:save_business_settings(_root(),request.form,_actor());flash("Rechnungssteller- und Dokumenteinstellungen gespeichert.")
    except ValueError as exc:flash(str(exc))
    return redirect(url_for(".template_manager"))

@bp.post("/templates/<template_id>/activate")
@login_required
def activate_template(template_id:str):
    if not _is_admin():abort(403)
    try:set_active_template(_root(),template_id,_actor());flash("Vorlage aktiviert.")
    except ValueError as exc:flash(str(exc))
    return redirect(url_for(".template_manager"))

@bp.get("/objects/invoice-catalog.json")
@login_required
def invoice_object_catalog():
    query=request.args.get("q","").strip(); store=ObjectStore(_root())
    if request.args.get("categories")=="1":
        items=[]
        for item in store.invoice_categories():
            if query and query.casefold() not in f"{item.get('display_id','')} {item.get('name','')} {item.get('invoice',{}).get('category','')}".casefold():continue
            effective=store.invoice_effective(item);items.append({"object_id":item["object_id"],"id":item["display_id"],"name":item["name"],"vat_rate":effective.get("default_vat_rate") or effective.get("vat_rate","") ,"net_price":effective.get("default_net_price") or effective.get("net_price","") ,"gross_price":effective.get("default_gross_price") or effective.get("gross_price","") ,"price_group":effective.get("default_price_group") or effective.get("price_group","")})
            if len(items)>=20:break
        return jsonify({"items":items})
    return jsonify({"items":store.invoice_candidates(query,20)})

@bp.get("/projects/invoice-candidates.json")
@login_required
def project_invoice_candidates():
    root,actor=_root(),_actor(); store=ProjectStore(root); billed=_billed_project_sources(root); items=[]
    for project in store.projects():
        if project.get("status") == "cancelled":continue
        projection=store.billing_projection(project["project_id"],actor)
        for line in projection["lines"]:
            ref=(project["project_id"],str(line["source_type"]),str(line["source_id"]))
            if ref in billed:continue
            minutes=int(line.get("minutes",0)); quantity=(Decimal(minutes)/Decimal(60)).quantize(QTY).normalize()
            items.append({"project_id":project["project_id"],"project_title":project["title"],"source_type":line["source_type"],"source_id":line["source_id"],"description":line["description"],"minutes":minutes,"quantity":format(quantity,"f"),"category":"","net_price":"","vat_rate":"19"})
    return jsonify({"items":items})

@bp.get("/contacts/<contact_id>/appointment-invoice-candidates.json")
@login_required
def appointment_invoice_candidates(contact_id: str):
    root, actor = _root(), _actor(); contacts = ContactStore(root)
    if not contacts.can_manage(contact_id, actor): abort(403)
    billed = _billed_appointment_sources(root); items = []
    for event in CalendarStore(root).events(actor):
        billing = event.get("billing", {}) if isinstance(event.get("billing"), dict) else {}
        if event.get("contact_id") != contact_id or event.get("event_id") in billed or not billing.get("billable"): continue
        if event.get("status", "active") in {"cancelled", "deleted", "moved"}: continue
        appointment_type = str(event.get("appointment_type") or "").strip(); description = str(billing.get("description") or "").strip()
        if not description:
            prefix = f"{appointment_type}: " if appointment_type else "Termin: "; description = f"{prefix}{event.get('title', 'Leistung')} ({str(event.get('start', ''))[:10]})"
        items.append({"source_type": "calendar_event", "source_id": event["event_id"], "event_id": event["event_id"], "event_start": event.get("start", ""), "appointment_type": appointment_type, "attendance": event.get("attendance", ""), "description": description, "quantity": billing.get("quantity", "1"), "net_price": billing.get("net_price", "0.00"), "vat_rate": billing.get("vat_rate", "19"), "currency": billing.get("currency", "EUR"), "category": "Termin"})
    return jsonify({"items": sorted(items, key=lambda item: item["event_start"], reverse=True)})

@bp.route("/contacts/<contact_id>/letter",methods=("GET","POST"))
@login_required
def contact_letter(contact_id:str):
    root,actor=_root(),_actor();contacts=ContactStore(root);contact=contacts.get(contact_id,actor)
    if not contacts.can_manage(contact_id,actor):abort(403)
    crm=ContactCRMStore(root).record(contact_id)
    selected=request.form.get("address","") if request.method=="POST" else request.args.get("address","")
    saved_address,addresses=address_labels(contact,crm,selected)
    selected_address_id=selected or next((item["id"] for item in addresses if item["label"]==saved_address),"")
    recipient=request.form.get("recipient",saved_address).strip() if request.method=="POST" else saved_address
    letter_templates=_business_template_choices(root,"letter")
    selected_template_id=preferred_template_id(crm,"letter",letter_templates,explicit_id=request.form.get("template_id","") if request.method=="POST" else "")
    if request.method=="POST" and request.form.get("body","").strip():
        try:
            if len(recipient)>5000:raise ValueError("recipient text is too long")
            tpl=_business_template(root,selected_template_id,"letter");subject=request.form.get("subject","").strip();pdf=_render_letter_with_template(root,tpl,recipient=recipient,subject=subject,body=request.form.get("body","").strip(),cover=request.form.get("cover")=="1",customer=letter_customer_context(contact,crm));document=_store_generated_pdf(root,contact_id,subject or "Brief",pdf,actor,"letter",tpl["template_id"]);flash("Brief erzeugt und mit dem CRM-Kontakt verknüpft.");return redirect(url_for("documents.detail",document_id=document["document_id"]))
        except ValueError as exc:flash(str(exc))
    return render_template("documents/contact_letter.html",contact=contact,crm=crm,address=recipient,addresses=addresses,selected_address_id=selected_address_id,templates=letter_templates,selected_template_id=selected_template_id,links=contact_links(root,contact_id))

def _invoice_task(root: Path, task_id: str, actor: str, contact_id: str, *, required: bool = True):
    if not task_id:
        return None
    from .todo_store import TodoStore

    task = next((item for item in TodoStore(root).items(actor) if item.get("id") == task_id), None)
    if task is None:
        if required:
            abort(404)
        return None
    if str(task.get("contact_id", "")) != contact_id:
        if required:
            abort(409)
        return None
    return task

@bp.route("/contacts/<contact_id>/invoice",methods=("GET","POST"))
@login_required
def contact_invoice(contact_id:str):
    root,actor=_root(),_actor();contacts=ContactStore(root)
    try:contact=contacts.get(contact_id,actor)
    except ValueError:abort(404)
    if not contacts.can_manage_contact(contact,actor):abort(403)
    draft_id=request.form.get("invoice_id","").strip() if request.method=="POST" else request.args.get("invoice_id","").strip(); draft=None
    if draft_id:
        try:draft=invoice(root,draft_id)
        except ValueError:abort(404)
        if draft.get("contact_id")!=contact_id or draft.get("status")!="draft":abort(409)
    task_id = (request.form.get("task_id", "").strip() if request.method == "POST" else
               str((draft or {}).get("task_id") or request.args.get("task_id", "")).strip())
    linked_task = _invoice_task(root, task_id, actor, contact_id, required=not bool(draft))
    crm=ContactCRMStore(root).record(contact_id);selected=request.form.get("address","") if request.method=="POST" else (draft.get("buyer",{}).get("address_id","") if draft else request.args.get("address",""));address,addresses=address_labels(contact,crm,selected);settings=business_settings(root);invoice_templates=_business_template_choices(root,"invoice");seller_accounts=company_bank_accounts(settings);selected_template_id=preferred_template_id(crm,"invoice",invoice_templates,explicit_id=request.form.get("template_id","") if request.method=="POST" else "",existing_id=(draft or {}).get("template_id",""));selected_bank_account_id=preferred_bank_account_id(settings,crm,explicit_id=request.form.get("bank_account_id","") if request.method=="POST" else "",existing_id=(draft or {}).get("seller",{}).get("bank_account_id",""))
    if request.method=="POST":
        try:
            if draft and task_id != str(draft.get("task_id", "")):
                abort(409)
            row=save_invoice_draft(root,contact_id,request.form,actor,draft_id)
            _v3_finance_sync(root,row,actor)
            if request.form.get("action")=="finalize":
                if _v3_finance_enabled(root):
                    from .v3_finance import finalize_invoice_tracked
                    row,document=finalize_invoice_tracked(root,row["invoice_id"],actor)
                else:
                    row,document=finalize_invoice(root,row["invoice_id"],actor)
                if row["zugferd"]["status"] == "validated": message = f"Invoice {row['invoice_number']} finalized, linked and technically validated." if g.language == "en" else f"Rechnung {row['invoice_number']} finalisiert, verknüpft und technisch validiert."
                else: message = f"Invoice {row['invoice_number']} was created, but technical validation failed: {row['zugferd']['status']}." if g.language == "en" else f"Rechnung {row['invoice_number']} wurde erzeugt, aber die technische Validierung ist fehlgeschlagen: {row['zugferd']['status']}."
                flash(message);return redirect(url_for(".invoice_detail",invoice_id=row["invoice_id"]))
            flash("Rechnungsentwurf schnell gespeichert. Es wurde noch keine endgültige Rechnungsnummer vergeben.");return redirect(url_for(".invoice_detail",invoice_id=row["invoice_id"]))
        except InvoiceFinalizationError as exc:flash(str(exc))
        except PermissionError:abort(403)
        except ValueError as exc:flash(str(exc))
    fields=contact.get("fields",{}); default_names=_recipient_names(contact); default_company=str(fields.get("company","")).strip(); default_person=next((name for name in default_names if name.casefold()!=default_company.casefold()),"")
    recipient={"type":draft.get("buyer",{}).get("recipient_type") if draft else ("company" if default_company else "private"),"company":draft.get("buyer",{}).get("company","") if draft else default_company,"contact":draft.get("buyer",{}).get("contact_name","") if draft else (default_person or str(fields.get("display_name","")).strip())}
    if request.method=="POST":recipient={"type":request.form.get("recipient_type","private"),"company":request.form.get("recipient_company",""),"contact":request.form.get("recipient_contact","")}
    selected_reference_invoice_id = (
        request.form.get("reference_invoice_id", "").strip() if request.method == "POST" else
        str((draft or {}).get("reference_invoice_id", ""))
    )
    all_invoice_rows = invoices(root)
    reference_invoices = invoice_reference_candidates(all_invoice_rows, contact_id, draft_id)
    try:
        from .contextflow.credit_hints import editor_engel_hints
        credit_hint, position_hints = editor_engel_hints(root, actor, contact_id, draft, all_invoice_rows)
    except (PermissionError, ValueError, OSError, KeyError, AttributeError, TypeError):
        credit_hint = position_hints = None
    payment_days = str(
        (date.fromisoformat(draft["due_date"])-date.fromisoformat(draft["issue_date"])).days
        if draft else crm.get("payment_days") or settings.get("default_payment_days") or "14"
    )
    return render_template(
        "documents/contact_invoice.html", contact=contact, crm=crm, address=address,
        addresses=addresses, templates=invoice_templates, business=settings, company_bank_accounts=seller_accounts, selected_template_id=selected_template_id, selected_bank_account_id=selected_bank_account_id, selected_bank_account=next((row for row in seller_accounts if row.get("account_id")==selected_bank_account_id),None),
        payment_days=payment_days,
        issue_date=draft.get("issue_date", date.today().isoformat()) if draft else date.today().isoformat(),
        service_date=draft.get("service_date", date.today().isoformat()) if draft else date.today().isoformat(),
        links=contact_links(root, contact_id), draft=draft, recipient=recipient,
        reference_invoices=reference_invoices,
        selected_reference_invoice_id=selected_reference_invoice_id,
        linked_task=linked_task,
        credit_hint=credit_hint,
        position_hints=position_hints,
    )

@bp.get("/invoices/<invoice_id>/draft.pdf")
@login_required
def invoice_draft_preview(invoice_id: str):
    root,actor=_root(),_actor()
    try:row=invoice(root,invoice_id)
    except ValueError:abort(404)
    if not ContactStore(root).can_manage(row["contact_id"],actor):abort(403)
    try:pdf=draft_invoice_pdf(root,row)
    except ValueError:abort(409)
    return send_file(io.BytesIO(pdf),as_attachment=False,download_name=f"{_safe_filename(row['invoice_number'])}.pdf",mimetype="application/pdf")

@bp.get("/contacts/<contact_id>/billing")
@login_required
def customer_billing(contact_id: str):
    root, actor = _root(), _actor(); contacts = ContactStore(root)
    try: contact = contacts.get(contact_id, actor)
    except ValueError: abort(404)
    if not contacts.can_manage_contact(contact, actor): abort(403)
    rows = [row for row in invoices(root) if row.get("contact_id") == contact_id]
    candidates = [item for item in contacts.contacts(actor) if item.get("contact_id") != contact_id and contacts.can_manage_contact(item, actor)]
    customer_documents = _customer_document_rows(root, contact_id, rows)
    return render_template("documents/customer_billing.html", contact=contact, rows=rows, customer_documents=customer_documents, credit=CustomerCreditLedger(root).account(contact_id), referrals=CustomerCreditLedger(root).referrals(contact_id), candidates=candidates, today=date.today().isoformat())

@bp.post("/contacts/<contact_id>/credits")
@login_required
def add_customer_credit(contact_id: str):
    root, actor = _root(), _actor()
    if not ContactStore(root).can_manage(contact_id, actor): abort(403)
    try:
        CustomerCreditLedger(root).add(contact_id, request.form.get("amount", ""), kind=request.form.get("kind", "topup"), tax_treatment=request.form.get("tax_treatment", ""), actor=actor, note=request.form.get("note", ""), reference=request.form.get("reference", ""), currency=request.form.get("currency", "EUR"), related_contact_id=request.form.get("related_contact_id", "")); flash("Kundenguthaben wurde revisionssicher gebucht.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for(".customer_billing", contact_id=contact_id))

@bp.post("/contacts/<contact_id>/referrals")
@login_required
def add_customer_referral(contact_id: str):
    root, actor = _root(), _actor(); referred_id = request.form.get("referred_id", "").strip(); contacts = ContactStore(root)
    if not contacts.can_manage(contact_id, actor) or not contacts.can_manage(referred_id, actor): abort(403)
    try:
        ledger = CustomerCreditLedger(root); ledger.add_referral(contact_id, referred_id, actor, request.form.get("note", "")); reward = request.form.get("reward_amount", "").strip()
        if reward: ledger.add(contact_id, reward, kind="referral", tax_treatment=request.form.get("tax_treatment", "manual_review"), actor=actor, note=f"Prämie für geworbenen Kunden {referred_id}", related_contact_id=referred_id)
        flash("Kundenwerbung wurde gespeichert.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for(".customer_billing", contact_id=contact_id))

@bp.post("/contacts/<contact_id>/credits/refund")
@login_required
def refund_customer_credit(contact_id: str):
    root, actor = _root(), _actor()
    if not ContactStore(root).can_manage(contact_id, actor): abort(403)
    try: CustomerCreditLedger(root).refund(contact_id, request.form.get("amount", ""), actor=actor, reference=request.form.get("reference", ""), note=request.form.get("note", ""), currency=request.form.get("currency", "EUR")); flash("Guthabenauszahlung wurde protokolliert.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for(".customer_billing", contact_id=contact_id))

def _verified_invoice_download(root: Path, row: dict[str, Any], actor: str):
    target = tempfile.TemporaryFile(mode="w+b")
    try:
        stored = result_or_raise(storage_for(root, actor).copy_verified_to(LogicalObjectId(str(row.get("document_id") or "")), target))
        target.seek(0)
        response = send_file(target, as_attachment=True, download_name=f"Rechnung-{_safe_filename(row['invoice_number'])}.pdf", mimetype="application/pdf", conditional=False, etag=False)
        response.content_length = stored.size
        if stored.version:
            response.set_etag(str(stored.version))
        response.make_conditional(request, accept_ranges=True, complete_length=stored.size)
        response.headers["Cache-Control"] = "private, no-store"
        response.call_on_close(target.close)
        return response
    except Exception:
        target.close()
        raise

@bp.get("/invoices/<invoice_id>/download")
@login_required
def invoice_download(invoice_id: str):
    if not has_feature(g.user, "documents"): abort(403)
    root, actor = _root(), _actor()
    try: row = invoice(root, invoice_id)
    except ValueError: abort(404)
    if not ContactStore(root).can_manage(row["contact_id"], actor): abort(403)
    if row.get("status") == "draft": return send_file(io.BytesIO(draft_invoice_pdf(root,row)),as_attachment=True,download_name=f"{_safe_filename(row['invoice_number'])}.pdf",mimetype="application/pdf")
    try: return _verified_invoice_download(root, row, actor)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Invoice download rejected (%s)", type(exc).__name__)
        abort(404)

@bp.get("/contacts/<contact_id>/invoices.zip")
@login_required
def customer_invoice_archive(contact_id: str):
    if not has_feature(g.user, "documents"): abort(403)
    root, actor = _root(), _actor()
    if not ContactStore(root).can_manage(contact_id, actor): abort(403)
    target = tempfile.TemporaryFile(mode="w+b"); count = 0
    try:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
            for row in invoices(root):
                if row.get("contact_id") != contact_id or not row.get("document_id"): continue
                try:
                    _write_verified_archive_member(root, actor, str(row["document_id"]), archive, f"Rechnung-{_safe_filename(row['invoice_number'])}.pdf")
                except FileNotFoundError: continue
                count += 1
        if count == 0: abort(404)
        target.seek(0)
        response = send_file(target, as_attachment=True, download_name=f"Rechnungen-{_safe_filename(contact_id)}.zip", mimetype="application/zip", conditional=False)
        response.headers["Cache-Control"] = "private, no-store"
        response.call_on_close(target.close)
        return response
    except (OSError, RuntimeError, ValueError) as exc:
        target.close()
        logger.warning("Customer invoice archive rejected (%s)", type(exc).__name__)
        abort(404)
    except Exception:
        target.close()
        raise

@bp.get("/contacts/<contact_id>/customer-documents.zip")
@login_required
def customer_document_archive_download(contact_id: str):
    if not has_feature(g.user, "documents"): abort(403)
    root, actor = _root(), _actor(); contacts = ContactStore(root)
    try: contact = contacts.get(contact_id, actor)
    except ValueError: abort(404)
    if not contacts.can_manage(contact_id, actor): abort(403)
    try: target, _summary = customer_document_archive(root, contact, actor)
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("Customer document archive rejected (%s)", type(exc).__name__)
        abort(404)
    try:
        response = send_file(target, as_attachment=True, download_name=f"Kundenakte-{_safe_filename(contact.get('fields', {}).get('display_name', contact_id))}.zip", mimetype="application/zip", conditional=False)
    except Exception:
        target.close()
        raise
    response.headers["Cache-Control"] = "private, no-store"
    response.call_on_close(target.close)
    return response

register_invoice_overview_routes(bp)

@bp.route("/invoices/new", methods=("GET", "POST"))
@login_required
def invoice_create_start():
    root, actor = _root(), _actor()
    contacts = ContactStore(root)
    if request.method == "POST":
        contact_id = request.form.get("contact_id", "").strip()
        task_id = request.form.get("task_id", "").strip()
        try:
            contact = contacts.get(contact_id, actor)
        except ValueError:
            abort(404)
        if not contacts.can_manage_contact(contact, actor):
            abort(403)
        if task_id:
            _invoice_task(root, task_id, actor, contact_id)
        return redirect(url_for(".contact_invoice", contact_id=contact_id, **({"task_id": task_id} if task_id else {})))

    query = request.args.get("q", "").strip()
    task_id = request.args.get("task_id", "").strip()
    linked_task = None
    if task_id:
        from .todo_store import TodoStore

        linked_task = next((item for item in TodoStore(root).items(actor) if item.get("id") == task_id), None)
        if linked_task is None:
            abort(404)
        task_contact_id = str(linked_task.get("contact_id", ""))
        if not task_contact_id:
            abort(409)
        if not contacts.can_manage(task_contact_id, actor):
            abort(403)
    folded_query = query.casefold()
    candidates = []
    for contact in contacts.contacts(actor):
        if not contacts.can_manage_contact(contact, actor):
            continue
        if linked_task and contact.get("contact_id") != linked_task.get("contact_id"):
            continue
        fields = contact.get("fields", {})
        label = str(fields.get("display_name", "")).strip()
        company = str(fields.get("company", "")).strip()
        searchable = f"{label} {company} {contact.get('contact_id', '')}".casefold()
        if folded_query and folded_query not in searchable:
            continue
        candidates.append({**contact, "invoice_start_label": label or company or contact["contact_id"]})
    candidates.sort(key=lambda contact: str(contact["invoice_start_label"]).casefold())
    return render_template("documents/invoice_create_start.html", contacts=candidates, query=query, task=linked_task)

@bp.get("/invoices/<invoice_id>")
@login_required
def invoice_detail(invoice_id:str):
    root, actor = _root(), _actor()
    try:row=invoice(root,invoice_id)
    except ValueError:abort(404)
    contacts=ContactStore(root);contact=contacts.get(row["contact_id"],actor)
    if not contacts.can_manage_contact(contact,actor):abort(403)
    try:
        related, candidates, annotations = invoice_relationship_context(root, row, actor)
        relation_error = False
    except (OSError, sqlite3.Error, ValueError) as exc:
        current_app.logger.warning(
            "Invoice sidecar read failed for %s (%s)", invoice_id, type(exc).__name__
        )
        related, candidates, annotations = [], [], []
        relation_error = True
    display = _display_invoice(root, row, invoice_state(row), include_lot_positions=_is_admin())
    return render_template(
        "documents/invoice_detail.html",
        invoice=display, contact=contact,
        related_invoices=related, related_invoice_candidates=candidates,
        invoice_relationship_types=(INVOICE_RELATION_TYPES_EN if g.language == "en" else INVOICE_RELATION_TYPES),
        annotations=annotations,
        linked_task=_invoice_task(
            root, str(row.get("task_id", "")), actor, row["contact_id"], required=False,
        ) if row.get("task_id") else None,
        relation_error=relation_error,
        today=date.today().isoformat(),
        credit=CustomerCreditLedger(root).account(row["contact_id"],row.get("currency","EUR")),
        write_off_reasons=sorted(WRITE_OFF_REASONS),
    ), 200, {"Cache-Control": "private, no-store"}

@bp.post("/invoices/<invoice_id>/payments")
@login_required
def invoice_payment(invoice_id:str):
    root,actor=_root(),_actor()
    try:row=invoice(root,invoice_id)
    except ValueError:abort(404)
    if not ContactStore(root).can_manage(row["contact_id"],actor):abort(403)
    try:
        updated=record_invoice_payment(root,invoice_id,request.form,actor);_v3_finance_sync(root,updated,actor);flash(translate(g.language,"invoice.payment.saved"))
    except ValueError as exc:
        keys={"invoice is already paid":"invoice.payment.error.paid","payment amount must be positive and not exceed the outstanding amount":"invoice.payment.error.amount","payment date must be a valid ISO date":"invoice.payment.error.date"}; flash(translate(g.language,keys.get(str(exc),"invoice.payment.error.default")))
    return redirect(url_for(".invoice_detail",invoice_id=invoice_id))

@bp.post("/invoices/<invoice_id>/write-off")
@login_required
def invoice_write_off(invoice_id: str):
    root, actor = _root(), _actor()
    try: row = invoice(root, invoice_id)
    except ValueError: abort(404)
    if not ContactStore(root).can_manage(row["contact_id"], actor): abort(403)
    error_keys = {"a draft invoice cannot be written off":"writeoff.error.draft","invoice has no collectible outstanding amount":"writeoff.error.no_outstanding","write-off reason is invalid":"writeoff.error.reason","a note is required for another write-off reason":"writeoff.error.note","write-off amount must be positive and not exceed the collectible outstanding amount":"writeoff.error.amount","write-off date must be a valid ISO date":"writeoff.error.date","write-off date cannot precede the invoice date":"writeoff.error.date_before_invoice","stopping collection requires writing off the full collectible outstanding amount":"writeoff.error.stop_requires_full"}
    try:
        updated=write_off_invoice(root, invoice_id, request.form, actor);_v3_finance_sync(root,updated,actor);flash(translate(g.language, "writeoff.saved"))
    except ValueError as exc: flash(translate(g.language, error_keys.get(str(exc), "writeoff.error")))
    return redirect(url_for(".invoice_detail", invoice_id=invoice_id))

@bp.post("/invoices/<invoice_id>/apply-credit")
@login_required
def invoice_apply_credit(invoice_id: str):
    root, actor = _root(), _actor()
    try: row = invoice(root, invoice_id)
    except ValueError: abort(404)
    if not ContactStore(root).can_manage(row["contact_id"], actor): abort(403)
    try:
        updated = apply_available_customer_credit(root, invoice_id, actor); _v3_finance_sync(root, updated, actor); amount = updated.get("credit_applied", "0.00"); flash("Kundenguthaben wurde auf die Rechnung angewendet." if amount != "0.00" else "Kein verrechenbares Kundenguthaben vorhanden.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for(".invoice_detail", invoice_id=invoice_id))

@bp.post("/invoices/<invoice_id>/credit-notes")
@login_required
def invoice_credit_note(invoice_id: str):
    root, actor = _root(), _actor()
    try: row = invoice(root, invoice_id)
    except ValueError: abort(404)
    if not ContactStore(root).can_manage(row["contact_id"], actor): abort(403)
    try:
        note, _document = create_credit_note(root, invoice_id, request.form.get("amount", ""), request.form.get("reason", ""), actor); _v3_finance_sync(root, invoice(root, invoice_id), actor); flash(f"Gutschrift {note['credit_note_number']} wurde erstellt.")
    except ValueError as exc: flash(str(exc))
    return redirect(url_for(".invoice_detail", invoice_id=invoice_id))

@bp.post("/contacts/<contact_id>/attach")
@login_required
def attach_existing(contact_id:str):
    if not has_feature(g.user, "documents"):
        abort(403)
    root,actor=_root(),_actor();contacts=ContactStore(root)
    if not contacts.can_manage(contact_id,actor):abort(403)
    document_id=request.form.get("document_id","").strip();store=DocumentStore(root)
    try:document=store.get_document(document_id)
    except ValueError:abort(404)
    metadata:dict[str,Any]={}
    if Path(str(document.get("last_path", ""))).suffix.casefold() == ".pdf":
        try:
            details = _inspect_stored_zugferd_pdf(root, document_id, actor)
        except (OSError, RuntimeError, ValueError) as exc:
            logger.warning("ZUGFeRD inspection rejected for document %s (%s)", document_id, type(exc).__name__)
            abort(404)
        if details.get("detected"):
            metadata["zugferd"]={key:value for key,value in details.items() if key!="raw_xml"};store.set_attribute(document_id,"zugferd_detected","yes",actor)
            for key in ("invoice_id","profile","currency","grand_total","due_payable"):
                if details.get(key):store.set_attribute(document_id,f"zugferd_{key}",str(details[key]),actor)
    attach_contact_document(root,contact_id,document_id,actor,relation=request.form.get("relation","correspondence"),metadata=metadata);flash("Dokument mit Kontakt verknüpft.");return redirect(url_for(".contact_letter",contact_id=contact_id))

@bp.get("/zugferd/<document_id>")
@login_required
def zugferd_details(document_id:str):
    if not has_feature(g.user, "documents"):
        abort(403)
    root=_root();store=DocumentStore(root)
    try:
        document=store.get_document(document_id)
        details = _inspect_stored_zugferd_pdf(root, document_id, _actor())
    except (OSError, RuntimeError, ValueError) as exc:
        logger.warning("ZUGFeRD inspection rejected for document %s (%s)", document_id, type(exc).__name__)
        abort(404)
    return render_template("documents/zugferd_details.html",document=document,details=details)

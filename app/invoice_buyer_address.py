"""Invoice-specific address selection and immutable draft address snapshots."""
from __future__ import annotations

import hashlib
import json
import re

from .business_document_generation import _recipient_names, address_labels
from .invoice_addresses import parse_free_text_invoice_address


def validate_address_mode(form):
    mode = str(form.get("address_mode", "existing")).strip()
    if mode not in {"existing", "manual", "free_text", "snapshot"}:
        raise ValueError("Ungültiger Rechnungsadressmodus.")
    return mode


def _selection(contact, candidate):
    """Bind the transient address index to the actual rendered candidate."""
    digest = hashlib.sha256(json.dumps([contact.get("contact_id"), candidate], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return f"current:{candidate['id']}:{digest}"


def invoice_address_choices(contact, crm, selected, draft):
    label, candidates = address_labels(contact, crm, selected)
    default = next((item["id"] for item in candidates if item["id"] == selected), "")
    if not default:
        default = next((item["id"] for item in candidates if item["type"].casefold() in {"billing", "rechnung", "rechnungsadresse"}), candidates[0]["id"] if candidates else "")
    choices = [{**item, "selection": _selection(contact, item)} for item in candidates]
    # A saved draft starts in snapshot mode; selecting a live address is deliberate.
    if draft:
        default = ""
    else:
        default = next((item["selection"] for item in choices if item["id"] == default), "")
    return label, choices, default


def _manual_address(form):
    street, postal, city = (str(form.get(f"billing_{key}", "")).strip() for key in ("street", "postal", "city"))
    country = str(form.get("billing_country", "DE")).strip().upper() or "DE"
    if not street or not postal or not city:
        raise ValueError("Für eine manuelle Rechnungsadresse sind Straße, PLZ und Ort erforderlich.")
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise ValueError("Das Land muss als zweistelliger ISO-Code angegeben werden.")
    if any(len(value) > 250 for value in (street, postal, city)):
        raise ValueError("Die Rechnungsadresse enthält zu lange Felder.")
    return {"id": "", "label": "\n".join((street, f"{postal} {city}", country)),
            "street": street, "postal": postal, "city": city, "country": country}


def _recipient(form, contact):
    fields = contact.get("fields", {})
    kind = str(form.get("recipient_type") or ("company" if fields.get("company") else "private")).strip().casefold()
    if kind not in {"private", "company"}:
        raise ValueError("recipient type must be private or company")
    company = str(form.get("recipient_company", "")).strip() if kind == "company" else ""
    person = str(form.get("recipient_contact", "")).strip()
    if kind == "private" and not person:
        raise ValueError("a private invoice requires a recipient name")
    if kind == "company" and not company:
        raise ValueError("a company invoice requires a company name")
    return {"name": company or person, "company": company, "contact_name": person, "recipient_type": kind}


def _recipient_lines(recipient):
    return [value for value in (recipient.get("company"), recipient.get("contact_name")) if value] or [recipient.get("name", "")]


def _snapshot_label(buyer, recipient):
    old_names = _recipient_lines(buyer)
    new_names = _recipient_lines(recipient)
    label = buyer["label"]
    if old_names == new_names:
        return label
    lines = label.splitlines()
    # Remove only the original saved recipient prefix, not live master-data names.
    if lines[:len(old_names)] == old_names:
        lines = lines[len(old_names):]
    elif lines and lines[0] == buyer.get("name"):
        lines = lines[1:]
    return "\n".join(new_names + lines)


def invoice_buyer(form, mode, contact, crm, existing):
    old = (existing or {}).get("buyer", {})
    selected = str(form.get("address", ""))
    electronic = {"scheme": str(form.get("buyer_ea_scheme", "") or "").strip(),
                  "id": str(form.get("buyer_ea_id", "") or "").strip()[:100]}
    # Older clients may still submit the saved positional ID. Never use it to
    # resolve against changed master data when editing an existing draft.
    legacy_snapshot = mode == "existing" and bool(old.get("address_id")) and selected == old["address_id"]
    if mode == "snapshot" or legacy_snapshot:
        if not existing or existing.get("status") != "draft" or existing.get("contact_id") != contact.get("contact_id") or not old.get("label"):
            raise ValueError("Keine gespeicherte Rechnungsadresse in diesem Entwurf vorhanden.")
        recipient = _recipient(form, contact)
        return {**old, **recipient, "label": _snapshot_label(old, recipient), "electronic_address": electronic}

    label, candidates = address_labels(contact, crm, selected)
    if mode == "manual":
        candidate = _manual_address(form)
    elif mode == "free_text":
        default = next((item for item in candidates if item["label"] == label), {})
        candidate = parse_free_text_invoice_address(form.get("billing_free_text", ""),
                                                    default_country=str(old.get("country") or default.get("country", "DE")))
    else:
        candidate = next((item for item in candidates if _selection(contact, item) == selected), None)
        if candidate is None and not existing:
            candidate = next((item for item in candidates if item["id"] == selected), None)
        if candidate is None:
            raise ValueError("Bitte eine gültige gespeicherte Rechnungsadresse auswählen (Kontaktadressen können sich geändert haben).")
    recipient = _recipient(form, contact)
    label = candidate["label"]
    fields = contact.get("fields", {})
    names = (*_recipient_names(contact), fields.get("display_name", ""), fields.get("company", ""))
    known_names = {str(value).strip().casefold() for value in names if str(value).strip()}
    lines = [line.strip() for line in label.splitlines() if line.strip() and line.strip().casefold() not in known_names]
    return {**recipient, "label": "\n".join(_recipient_lines(recipient) + lines),
            "address_mode": mode, "free_text": label if mode == "free_text" else "",
            "address_id": candidate["id"], "street": candidate.get("street", label),
            "postal": candidate.get("postal", ""), "city": candidate.get("city", ""),
            "country": candidate.get("country") or "DE", "vat_id": crm.get("vat_id", ""),
            "tax_number": crm.get("tax_number", ""), "electronic_address": electronic}

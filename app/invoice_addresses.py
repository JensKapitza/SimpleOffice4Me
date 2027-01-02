"""Invoice address parsing, revision-bound selection and buyer snapshots."""

from copy import deepcopy
import hashlib
import json
import re

def parse_free_text_invoice_address(value: object, default_country: str = "DE") -> dict[str, str]:
    """Preserve the user's invoice address literally; structured fields are best-effort."""
    raw = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [line.strip() for line in raw.split("\n") if line.strip()]
    if len(raw) > 1000 or len(lines) < 2:
        raise ValueError("Freitextadresse benötigt mindestens zwei Zeilen (maximal 1000 Zeichen).")
    result = {"id": "", "label": raw, "street": "", "postal": "", "city": "",
              "country": str(default_country or "DE").upper()}
    has_country = len(lines) >= 3 and bool(re.fullmatch(r"[A-Za-z]{2}", lines[-1]))
    postal_city = lines[-2] if has_country else lines[-1]
    parts = postal_city.split(maxsplit=1)
    if has_country:
        result["country"] = lines[-1].upper()
    if len(parts) == 2 and parts[0].rstrip(",").isdigit() and lines[:-2 if has_country else -1]:
        result["street"] = " ".join(lines[:-2] if has_country else lines[:-1])
        result["postal"] = parts[0].rstrip(",")
        result["city"] = parts[1]
    return result


def invoice_address_options(contact: dict, candidates: list[dict]) -> list[dict]:
    """Version-bound selectors, not positional IDs or long-lived source IDs.

    Start with the shared address projection (also used by letters). A contact
    address's persistent UUID is included when available; CRM legacy rows
    have no UUID, so equal projected values are equivalent. A content or role
    change invalidates a selector, while reordering does not.
    """
    result = {}
    contact_addresses = contact.get("addresses", [])
    for candidate in candidates:
        source, _, index = str(candidate["id"]).partition("-")
        source_id = ""
        if source == "contact" and index.isdecimal() and int(index) < len(contact_addresses):
            source_id = str(contact_addresses[int(index)].get("id", ""))
        values = {key: value for key, value in candidate.items() if key != "id"}
        payload = [str(contact["contact_id"]), source, source_id, values]
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        selector = "address-v1-" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        result.setdefault(selector, {**values, "id": selector})
    return list(result.values())


def default_invoice_address(options: list[dict]) -> dict | None:
    return next(
        (item for item in options if item["type"].casefold() in {"billing", "rechnung", "rechnungsadresse"}),
        options[0] if options else None,
    )


def has_buyer_snapshot(draft: dict | None) -> bool:
    buyer = (draft or {}).get("buyer")
    return isinstance(buyer, dict) and bool(str(buyer.get("label") or "").strip())


def invoice_address_context(contact: dict, candidates: list[dict], draft: dict | None,
                            requested: str | None, posted_mode: str | None = None) -> dict:
    """Render one exact selection; stale/explicit invalid requests stay blank."""
    options = invoice_address_options(contact, candidates)
    can_keep = has_buyer_snapshot(draft)
    if posted_mode is not None:
        mode = posted_mode if posted_mode in {"existing", "manual", "free_text", "snapshot"} else "existing"
    else:
        mode = "snapshot" if can_keep else "existing" if options or requested is not None else "manual"
    if mode == "snapshot" and not can_keep:
        mode = "existing" if options else "manual"
    choice = (default_invoice_address(options) if requested is None and not can_keep else
              next((item for item in options if item["id"] == requested), None))
    return {
        "addresses": options, "selected_address_id": choice["id"] if choice else "",
        "address": choice["label"] if choice else "", "invoice_address_mode": mode,
        "can_keep_buyer_snapshot": can_keep,
    }


def invoice_buyer_snapshot(contact: dict, crm: dict, candidates: list[dict], form,
                           address_mode: str, existing: dict | None,
                           contact_names: list[str]) -> dict:
    """Resolve the current selected address or retain the authoritative draft buyer."""
    if address_mode == "snapshot":
        if (not existing or existing.get("status") != "draft"
                or existing.get("contact_id") != contact.get("contact_id") or not has_buyer_snapshot(existing)):
            raise ValueError("Gespeicherter Rechnungsempfänger ist nur für einen passenden Entwurf verfügbar.")
        return deepcopy(existing["buyer"])

    options = invoice_address_options(contact, candidates)
    selected = str(form.get("address", ""))
    candidate = next((item for item in options if item["id"] == selected), None)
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
        candidate = {"id": "", "label": "\n".join((street, f"{postal} {city}", country)),
                     "street": street, "postal": postal, "city": city, "country": country}
    elif address_mode == "free_text":
        fallback = candidate or default_invoice_address(options) or {}
        candidate = parse_free_text_invoice_address(form.get("billing_free_text", ""),
                                                    default_country=str(fallback.get("country", "DE")))
    elif address_mode != "existing":
        raise ValueError("Ungültiger Rechnungsadressmodus.")
    if not candidate:
        raise ValueError("Bitte eine gültige gespeicherte Rechnungsadresse auswählen (Auswahl ggf. neu laden).")

    fields = contact.get("fields", {})
    recipient_type = str(form.get("recipient_type") or ("company" if fields.get("company") else "private")).strip().casefold()
    if recipient_type not in {"private", "company"}:
        raise ValueError("recipient type must be private or company")
    company = str(form.get("recipient_company", "")).strip()
    person = str(form.get("recipient_contact", "")).strip()
    if recipient_type == "private" and not person:
        raise ValueError("a private invoice requires a recipient name")
    if recipient_type == "company" and not company:
        raise ValueError("a company invoice requires a company name")
    known_names = {str(value).strip().casefold() for value in (
        *contact_names, fields.get("display_name", ""), fields.get("company", "")) if str(value).strip()}
    label = candidate["label"]
    address_lines = [line.strip() for line in label.splitlines()
                     if line.strip() and line.strip().casefold() not in known_names]
    recipient_lines = [person] if recipient_type == "private" else [company, *([person] if person else [])]
    return {
        "name": person if recipient_type == "private" else company,
        "label": "\n".join(recipient_lines + address_lines),
        "address_mode": address_mode, "free_text": label if address_mode == "free_text" else "",
        "recipient_type": recipient_type, "company": company if recipient_type == "company" else "",
        "contact_name": person, "address_id": candidate["id"],
        "street": candidate.get("street", label), "postal": candidate.get("postal", ""),
        "city": candidate.get("city", ""), "country": candidate.get("country") or "DE",
        "vat_id": crm.get("vat_id", ""), "tax_number": crm.get("tax_number", ""),
        "electronic_address": {"scheme": str(form.get("buyer_ea_scheme", "") or "").strip(),
                               "id": str(form.get("buyer_ea_id", "") or "").strip()[:100]},
    }

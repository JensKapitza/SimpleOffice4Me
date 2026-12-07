"""Read validated primary and supplementary vCard values without altering a contact."""

from .contact_store import ContactStore
from .vcard_utils import split_content_line


def raw_property_value(line):
    _, separator, value = split_content_line(str(line))
    return ContactStore._unescape_vcard_text(value).strip() if separator else ""


def property_values(fields, field, property_name):
    primary = str(fields.get(field) or "").strip()
    if primary:
        yield primary
    for key, raw in fields.items():
        if not str(key).startswith("vcard_"):
            continue
        safe = ContactStore._safe_raw_vcard_line(str(raw))
        if safe and ContactStore._vcard_property_name(safe) == property_name:
            value = raw_property_value(safe)
            if value:
                yield value

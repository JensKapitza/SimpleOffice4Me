"""Read validated primary and supplementary vCard values without altering a contact."""

from .contact_store import ContactStore


def raw_property_value(line):
    text = str(line)
    quoted = False
    for index, character in enumerate(text):
        if character == '"':
            quoted = not quoted
        elif character == ":" and not quoted:
            return ContactStore._unescape_vcard_text(text[index + 1:]).strip()
    return ""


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

"""Canonical date-only contact values with optional unknown year."""
from datetime import date
import re


def normal_birthday(value):
    """Accept full or yearless dates without interpreting times or text."""
    if not isinstance(value, str) or not value:
        return ""
    if re.fullmatch(r"[0-9]{8}", value):
        value = f"{value[:4]}-{value[4:6]}-{value[6:]}"
    elif re.fullmatch(r"--[0-9]{4}", value):
        value = f"{value[:4]}-{value[4:]}"
    try:
        if re.fullmatch(r"--[0-9]{2}-[0-9]{2}", value):
            date.fromisoformat("2000-" + value[2:])
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            date.fromisoformat(value)
        else:
            return ""
        return value
    except ValueError:
        return ""


def vcard4_birthday(value):
    """Use RFC 6350 basic-form dates while leaving an unknown year unknown."""
    canonical = normal_birthday(value)
    prefix = "--" if canonical.startswith("--") else ""
    return prefix + canonical.replace("-", "")

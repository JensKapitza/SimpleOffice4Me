"""Literal name queries and stable display-only case member ordering."""
from pathlib import PurePosixPath
import unicodedata


def name_query(query: str) -> tuple[bool, str]:
    field, separator, value = query.partition(":")
    if not separator or field.strip().casefold() != "name":
        return False, query
    value = value.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        value = value[1:-1].strip()
    return True, value


def folded_name(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def case_member_sort_key(document: dict) -> tuple[str, str, str]:
    path = str(document.get("last_path", ""))
    return folded_name(PurePosixPath(path).name), folded_name(path), str(document["document_id"])

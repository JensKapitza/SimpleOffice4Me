"""Classify existing free-text object types without modifying stored objects."""

_SOFTWARE_TYPES = frozenset({
    "software", "licence", "license", "lizenz", "software license", "software licence",
    "software lizenz", "softwarelizenz", "softwarelizenzen",
})


def is_software_type(value):
    if not isinstance(value, str):
        return False
    return " ".join(value.casefold().replace("-", " ").split()) in _SOFTWARE_TYPES

"""Resolve exact scan identities without guessing a physical copy."""
from __future__ import annotations

import re

def exact_scan_items(store, value):
    code = str(value or "").strip()
    if not code:
        return []
    try:
        if re.fullmatch(r"[0-9a-f-]{36}", code, re.IGNORECASE) or code.startswith("#") or code.isdigit():
            return [store.object(code)]
    except ValueError:
        pass
    candidates = store.objects(code)
    folded = code.casefold()
    matches = []
    for item in candidates:
        fields = item.get("fields", {}) if isinstance(item.get("fields"), dict) else {}
        exact = {
            str(item.get("identifier", "")).strip().casefold(),
            str(item.get("display_id", "")).strip().casefold(),
            str(item.get("original_display_id", "")).strip().casefold(),
            str(fields.get("isbn", "")).strip().casefold(),
            str(fields.get("barcode", "")).strip().casefold(),
        }
        if folded in exact:
            matches.append(item)
    return matches


def own_scan_choices(library, matches, actor):
    """Only expose owned copy identities and owned canonical paths."""
    owned = [item for item in matches if item.get("created_by") == actor]
    if len(owned) > 25:
        return []  # Avoid an unbounded UI; individual labels remain usable.
    paths = library.owned_assignment_paths(actor, {item["object_id"] for item in owned})
    return [{"object_id": item["object_id"], "display_id": item["display_id"],
             "name": item["name"], "location": paths.get(item["object_id"], "")}
            for item in owned]

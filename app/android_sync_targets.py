"""Look up exactly-linked, owned Android destinations, without store writes."""
import hashlib
import json
from unicodedata import category

from .android_sync_review import ANDROID_IMPORT_PROVIDER, canonical
from .android_managed_snapshot import calendar_picker_choices
from .calendar_collections import CALENDAR_ID, CalendarCollections
from .contact_store import ContactStore

PROVIDER = ANDROID_IMPORT_PROVIDER
MAX_STORE_BYTES = 32 * 1024 * 1024


def strict_store(path, field):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_STORE_BYTES + 1)
    except FileNotFoundError:
        return {field: []}
    except OSError as exc:
        raise ValueError("Destination could not be read") from exc
    if len(raw) > MAX_STORE_BYTES:
        raise ValueError("Destination exceeds the local review limit")
    data = json.loads(raw)
    if not isinstance(data, dict) or type(data.get(field)) is not list:
        raise ValueError("Invalid destination store")
    rows = data[field]
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid destination row")
    return data


def strict_rows(path, field):
    return strict_store(path, field)[field]


MAX_CALENDAR_IMPORT_TARGETS = 100


def owned_calendar_import_targets(root, actor):
    """Provide only owned writable calendar names and IDs, never events or ACLs."""
    collections = CalendarCollections(root)
    choices = []
    identifiers = set()
    for row in strict_rows(collections.path, "calendars"):
        if row.get("owner") != actor:
            continue
        calendar_id, name = row.get("calendar_id"), row.get("name")
        if (type(calendar_id) is not str or not CALENDAR_ID.fullmatch(calendar_id)
                or calendar_id in identifiers or type(name) is not str or len(name) > 120):
            raise ValueError("Invalid calendar destination")
        identifiers.add(calendar_id)
        plain = "".join(" " if category(ch) in {"Cc", "Cf", "Cs"} else ch for ch in name)
        choices.append({"calendar_id": calendar_id, "name": " ".join(plain.split()) or calendar_id})
        if len(choices) > MAX_CALENDAR_IMPORT_TARGETS:
            raise OverflowError("Too many calendar destinations")
    if "default" not in identifiers:
        choices.append({"calendar_id": "default", "name": collections.default(actor)["name"]})
    if len(choices) > MAX_CALENDAR_IMPORT_TARGETS:
        raise OverflowError("Too many calendar destinations")
    choices.sort(key=lambda item: (item["calendar_id"] != "default", item["name"].casefold(), item["calendar_id"]))
    return [{"id": item["calendar_id"], "label": item["picker_label"]} for item in calendar_picker_choices(choices)]


def source_key(batch, principal, record_id):
    return hashlib.sha256(canonical([
        PROVIDER, principal, batch.source, batch.enrollment, batch.android_scope, record_id,
    ])).hexdigest()


def inspect_target(root, actor, principal, batch):
    if batch.source == "contacts":
        store = ContactStore(root)
        owned = [row for row in strict_rows(store.contacts_path, "contacts")
                 if (row.get("owner") or row.get("created_by")) == actor]
        target, label = ("personal", actor), "Persönliches Adressbuch"
    else:
        collections = CalendarCollections(root)
        strict_rows(collections.path, "calendars")
        calendar = collections.get(batch.office_scope, actor, write=True)
        if calendar.get("owner") != actor:
            raise PermissionError("Not an owned destination")
        owned = [row for row in strict_rows(collections.events.path, "events") if row.get("owner") == actor]
        target = (batch.office_scope, actor, calendar.get("updated_at", ""),
                  calendar.get("name", ""), calendar.get("timezone", ""), calendar.get("access", {}))
        label = calendar.get("name") or "Persönlich"
    wanted = {source_key(batch, principal, row["id"]) for row in batch.rows}
    linked = {}
    for row in owned:
        source = row.get("source")
        if not isinstance(source, dict) or source.get("provider") != PROVIDER:
            continue
        key = source.get("source_id")
        if not isinstance(key, str) or key not in wanted:
            continue
        if batch.source == "calendar" and (row.get("calendar_id") or "default") != batch.office_scope:
            raise ValueError("This Android source is already linked to another calendar")
        if key in linked:
            raise ValueError("Ambiguous existing Android link")
        linked[key] = row
    return label, len(linked), hashlib.sha256(canonical([target, linked])).hexdigest()

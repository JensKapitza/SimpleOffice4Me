"""Look up exactly-linked, owned Android destinations, without store writes."""
import hashlib
import json
from unicodedata import category

from .android_sync_review import ANDROID_IMPORT_PROVIDER, canonical
from .android_managed_snapshot import calendar_picker_choices
from .calendar_collections import CALENDAR_ID, CalendarCollections
from .contact_store import DEFAULT_SCHEMA, ContactStore

PROVIDER = ANDROID_IMPORT_PROVIDER
MAX_STORE_BYTES = 32 * 1024 * 1024


def strict_mapping(path, default):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_STORE_BYTES + 1)
    except FileNotFoundError:
        return default
    except OSError as exc:
        raise ValueError("Destination could not be read") from exc
    if len(raw) > MAX_STORE_BYTES:
        raise ValueError("Destination exceeds the local review limit")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Invalid destination store")
    return data


def strict_store(path, field):
    data = strict_mapping(path, {field: []})
    if type(data.get(field)) is not list:
        raise ValueError("Invalid destination rows")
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


def _owns_contact(row, actor):
    return (row.get("owner") or ContactStore._principal(str(row.get("created_by", "")))) == actor


def contact_import_schema(store):
    data = strict_mapping(store.schema_path, DEFAULT_SCHEMA)
    aliases = data.get("aliases", {})
    required = data.get("required", DEFAULT_SCHEMA["required"])
    if (type(aliases) is not dict or not all(type(values) is list and all(type(value) is str for value in values)
                                            for values in aliases.values())
            or type(required) is not list or not all(type(value) is str for value in required)):
        raise ValueError("Invalid contact field settings")
    return {"aliases": {**DEFAULT_SCHEMA["aliases"], **aliases}, "required": required}


def contact_import_state(store, actor, principal, batch):
    schema = contact_import_schema(store)
    payload = strict_store(store.contacts_path, "contacts")
    archived = strict_rows(store.deleted_contacts_path, "contacts")
    wanted = {source_key(batch, principal, row["id"]) for row in batch.rows}
    linked = {}

    def add(row, state):
        source = row.get("source")
        if not _owns_contact(row, actor) or not isinstance(source, dict) or source.get("provider") != PROVIDER:
            return
        key = source.get("source_id")
        if not isinstance(key, str) or key not in wanted:
            return
        if key in linked:
            raise ValueError("Ambiguous existing Android link")
        linked[key] = (state, row)

    for row in payload["contacts"]:
        add(row, "active")
    for item in archived:
        row = item.get("contact")
        if not isinstance(row, dict):
            raise ValueError("Invalid deleted-contact record")
        add(row, "archived")
    revision = hashlib.sha256(canonical([("personal", actor), schema, linked])).hexdigest()
    return schema, payload, linked, revision


def calendar_import_state(root, actor, principal, batch, *, data=None):
    collections = CalendarCollections(root)
    strict_rows(collections.path, "calendars")
    calendar = collections.get(batch.office_scope, actor, write=True)
    if calendar.get("owner") != actor:
        raise PermissionError("Not an owned destination")
    events = strict_rows(collections.events.path, "events") if data is None else data["events"]
    owned = [row for row in events if row.get("owner") == actor]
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
        if (row.get("calendar_id") or "default") != batch.office_scope:
            raise ValueError("This Android source is already linked to another calendar")
        if key in linked:
            raise ValueError("Ambiguous existing Android link")
        linked[key] = row
    return label, linked, hashlib.sha256(canonical([target, linked])).hexdigest()


def inspect_target(root, actor, principal, batch):
    if batch.source == "contacts":
        _, _, linked, revision = contact_import_state(ContactStore(root), actor, principal, batch)
        return "Persönliches Adressbuch", len(linked), revision
    label, linked, revision = calendar_import_state(root, actor, principal, batch)
    return label, len(linked), revision

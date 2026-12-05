"""Non-destructive first import of reviewed Android contact rows."""
import time

from .android_sync_baseline import import_origin
from .android_sync_review import confirm_review
from .android_sync_targets import contact_import_state, source_key
from .contact_store import ContactStore
from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock
from .v3_activity import emit_activity_best_effort


CONTACT_DETAILS = {"phones": ("phone", "TEL"), "emails": ("email", "EMAIL")}


def contact_vcard_detail(property_name, value):
    escaped = value.replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;")
    property_line = ContactStore._safe_raw_vcard_line(f"{property_name}:{escaped}")
    if not property_line:
        raise ValueError("Unsupported contact detail")
    return property_line


def _fields(candidate):
    values = {"display_name": candidate["name"], "first_name": candidate["first_name"],
              "last_name": candidate["last_name"], "birthday": candidate["birthday"]}
    for plural, (kind, vcard_name) in CONTACT_DETAILS.items():
        entries = candidate[plural]
        if entries:
            values[kind] = entries[0]
        for i, value in enumerate(entries[1:]):
            values[f"custom_vcard_{i:03d}_{vcard_name.lower()}"] = contact_vcard_detail(vcard_name, value)
    return values


def apply_new_contacts(root, actor, principal, session_digest, secret, batch, token):
    """Reuse the normal contact lock and record builder, committing one batch write."""
    if batch.source != "contacts":
        raise ValueError("Unsupported import type")
    store = ContactStore(root)
    store._require_actor(actor)
    with exclusive_file_lock(store.control / ".contacts-write.lock"):
        schema, payload, linked, revision = contact_import_state(store, actor, principal, batch)
        confirm_review(secret, batch, token, actor=principal, session=session_digest,
                       target_revision=revision, now=int(time.time()))
        created = []
        for candidate in batch.rows:
            identity = source_key(batch, principal, candidate["id"])
            if identity in linked:
                continue
            fields = store._validated_fields(_fields(candidate), schema=schema)
            origin = import_origin(secret, principal, batch.source, identity, candidate)
            created.append(store._materialize_contact(fields, actor, source=origin))
        if created:
            payload["contacts"].extend(created)
            atomic_json_write(store.contacts_path, payload)
            for contact in created:
                store.history.record("contact_created", actor, "contacts", contact["contact_id"], contact)
                emit_activity_best_effort(store.root, "contact.created", actor, entity_type="contact",
                                          entity_id=contact["contact_id"], source="contact_store")
    return len(created)

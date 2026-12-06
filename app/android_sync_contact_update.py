"""Apply one confirmed Android contact edit or additive detail update to its exact owned link."""
import time

from .android_sync_baseline import import_origin, plan_from_origin
from .android_sync_contact_import import CONTACT_DETAILS, contact_vcard_detail
from .android_sync_preview import _contact_office
from .android_sync_reconcile import Decision, birthday_conflict
from .android_sync_review import StaleReview, confirm_review, issue_review
from .android_sync_targets import contact_import_state, source_key
from .contact_store import ContactStore
from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock
from .v3_activity import emit_activity_best_effort

_PURPOSE = "android-contact-update-v1"
_WRITABLE = {"name": "display_name", "first_name": "first_name", "last_name": "last_name", "birthday": "birthday"}


def _plan(store, actor, principal, secret, batch, resolve):
    if batch.source != "contacts" or len(batch.rows) != 1:
        raise ValueError("Confirm one selected Android contact")
    device = batch.rows[0]
    identity = source_key(batch, principal, device["id"])
    schema, payload, linked, revision = contact_import_state(store, actor, principal, batch)
    state, existing = linked.get(identity, ("unlinked", None))
    if state != "active":
        raise StaleReview("The selected Android contact has no active owned link")
    office = _contact_office(device["id"], existing)
    diff = plan_from_origin(secret, principal, batch.source, identity, existing.get("source"), device, office)
    changes = diff.to_office
    if resolve:
        if not birthday_conflict(diff, device, office):
            raise StaleReview("The selected birthday conflict has changed")
        changes = (("birthday", device["birthday"]),)
    elif diff.decision is not Decision.IMPORT or any(
            field not in _WRITABLE and field not in CONTACT_DETAILS for field, _ in changes):
        raise StaleReview("No supported conflict-free Android-only edit")
    if any(field == "name" for field, _ in changes) and any(
            row is not existing and row.get("fields", {}).get("company_contact_id") == existing["contact_id"]
            for row in payload["contacts"]):
        raise StaleReview("Use the SimpleOffice contact editor for linked companies")
    fields = _changed_fields(schema, existing, device, office, changes)
    return device, identity, payload, revision, existing, changes, fields


def review_contact_update(root, actor, principal, session, secret, batch, *, resolve=False):
    device, _, _, revision, existing, changes, _ = _plan(ContactStore(root), actor, principal, secret, batch, resolve)
    token = issue_review(secret, batch, actor=principal, session=session, target_revision=revision,
                         now=int(time.time()), purpose=_PURPOSE + (":birthday-conflict" if resolve else ""))
    fields = [field for field, _ in changes]
    if resolve:
        return token, fields, _contact_office(device["id"], existing)["birthday"]
    return token, fields


def _changed_fields(schema, existing, device, office, changes):
    fields = dict(existing["fields"])
    for field, value in changes:
        if field in CONTACT_DETAILS:
            primary, property_name = CONTACT_DETAILS[field]
            if primary not in schema["aliases"] or not set(office[field]) < set(value):
                raise StaleReview("Only new Android contact details can be added; existing details are unchanged")
            _append_contact_details(fields, primary, property_name, office[field], value)
            continue
        target = _WRITABLE[field]
        if target not in schema["aliases"]:
            raise StaleReview("The contact field is no longer configured")
        if value:
            fields[target] = value
        else:
            fields.pop(target, None)
    if not fields.get("display_name"):
        name = " ".join(part for part in (fields.get("first_name"), fields.get("last_name")) if part)
        if name:
            fields["display_name"] = name
    if any(not fields.get(field) for field in schema["required"]):
        raise StaleReview("The Android values would clear a required field")
    if _contact_office(device["id"], {"fields": fields}) != {
            **device, "name": device["name"] or " ".join(
                part for part in (device["first_name"], device["last_name"]) if part)}:
        raise StaleReview("The edited contact does not preserve the reviewed values")
    return fields


def _append_contact_details(fields, primary, property_name, previous, proposed):
    suffix = property_name.lower()
    new_values = sorted(set(proposed) - set(previous))
    if not previous:
        fields[primary] = new_values.pop(0)
    # Keep labels, the original primary value, and every pre-existing raw row.
    # Existing vCard keys may include unrelated properties or sparse indices.
    vacant = (f"vcard_{i:03d}_{suffix}" for i in range(1000)
              if f"vcard_{i:03d}_{suffix}" not in fields)
    for value in new_values:
        key = next(vacant, None)
        if key is None:
            raise StaleReview("No safe room for additional Android contact fields")
        fields[key] = contact_vcard_detail(property_name, value)


def apply_contact_update(root, actor, principal, session, secret, batch, token, *, resolve=False):
    store = ContactStore(root)
    store._require_actor(actor)
    with exclusive_file_lock(store.control / ".contacts-write.lock"):
        device, identity, payload, revision, existing, changes, fields = _plan(store, actor, principal, secret, batch, resolve)
        confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                       now=int(time.time()), purpose=_PURPOSE + (":birthday-conflict" if resolve else ""))
        origin = {**existing["source"], **import_origin(secret, principal, batch.source, identity, device)}
        contact_id = existing["contact_id"]
        updated = {**existing, **store._materialize_contact(fields, actor, contact_id, origin, existing)}
        payload["contacts"] = [updated if row is existing else row for row in payload["contacts"]]
        atomic_json_write(store.contacts_path, payload)
        store.history.record("contact_updated", actor, "contacts", contact_id, updated)
        emit_activity_best_effort(store.root, "contact.updated", actor, entity_type="contact", entity_id=contact_id,
                                  source="contact_store")
    return [field for field, _ in changes]

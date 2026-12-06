"""Reviewed append-only contact detail delivery to a linked local Android raw contact."""
import time

from .android_sync_baseline import import_origin, plan_from_origin
from .android_sync_contact_export import LOCAL_CONTACT_SCOPE
from .android_sync_contact_import import CONTACT_DETAILS
from .android_sync_preview import _contact_office
from .android_sync_reconcile import Decision
from .android_sync_review import StaleReview, confirm_review, issue_review
from .android_sync_targets import contact_import_state, source_key
from .contact_store import ContactStore
from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock

_PURPOSE = "android-local-contact-details-export-v1"


def _additions(diff, device):
    if diff.decision is not Decision.EXPORT or not diff.to_android:
        raise StaleReview("Only conflict-free local Android contact additions can be reviewed")
    values = {}
    for field, projected in diff.to_android:
        if field not in CONTACT_DETAILS:
            raise StaleReview("Review contact details separately from other fields")
        old, new = set(device[field]), set(projected)
        added = new - old
        if not old.issubset(new) or len(added) != 1:
            raise StaleReview("Only one new value per field may be added without replacing any")
        values[CONTACT_DETAILS[field][0]] = next(iter(added))
    return values


def _plan(store, actor, principal, secret, batch):
    if batch.source != "contacts" or batch.android_scope != LOCAL_CONTACT_SCOPE or len(batch.rows) != 1:
        raise PermissionError("The Android target must be one on-device contact")
    device = batch.rows[0]
    identity = source_key(batch, principal, device["id"])
    _, payload, linked, revision = contact_import_state(store, actor, principal, batch)
    state, existing = linked.get(identity, ("unlinked", None))
    if state != "active":
        raise StaleReview("The selected Android contact has no active owned link")
    office = _contact_office(device["id"], existing)
    diff = plan_from_origin(secret, principal, batch.source, identity, existing.get("source"), device, office)
    return _additions(diff, device), office, identity, existing, payload, revision


def review_contact_details(root, actor, principal, session, secret, batch):
    additions, _, _, _, _, revision = _plan(ContactStore(root), actor, principal, secret, batch)
    token = issue_review(secret, batch, actor=principal, session=session, target_revision=revision,
                         now=int(time.time()), purpose=_PURPOSE)
    return token, additions


def authorize_contact_details(root, actor, principal, session, secret, batch, token):
    additions, _, _, _, _, revision = _plan(ContactStore(root), actor, principal, secret, batch)
    confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                   now=int(time.time()), purpose=_PURPOSE)
    return additions


def acknowledge_contact_details(root, actor, principal, session, secret, batch, token, observed):
    store = ContactStore(root)
    with exclusive_file_lock(store.control / ".contacts-write.lock"):
        _, expected, identity, existing, payload, revision = _plan(store, actor, principal, secret, batch)
        confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                       now=int(time.time()), purpose=_PURPOSE)
        if observed != expected:
            raise StaleReview("Android read-back did not match the confirmed additions")
        source = import_origin(secret, principal, batch.source, identity, observed)
        updated = {**existing, "source": {**existing["source"], **source}}
        payload["contacts"] = [updated if row is existing else row for row in payload["contacts"]]
        atomic_json_write(store.contacts_path, payload)
        store.history.record("contact_android_details_confirmed", actor, "contacts", updated["contact_id"], updated)

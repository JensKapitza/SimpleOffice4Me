"""Reviewed delivery of a birthday correction to a linked on-device contact."""
import hashlib
import time

from .android_sync_baseline import import_origin, plan_from_origin
from .android_sync_preview import _contact_office
from .android_sync_reconcile import Decision, birthday_conflict
from .android_sync_review import StaleReview, confirm_review, issue_review
from .android_sync_targets import contact_import_state, source_key
from .contact_store import ContactStore
from .document_store import atomic_json_write
from .file_lock import exclusive_file_lock

_PURPOSE = "android-local-birthday-export-v1"
_SCOPE_NAME = b"android-contacts-v1"
# AndroidContactImportProvider.scope(null, null, null). Never permit an account-backed scope.
LOCAL_CONTACT_SCOPE = "contacts-" + hashlib.sha256(
    b"\x01" + len(_SCOPE_NAME).to_bytes(2, "big") + _SCOPE_NAME + b"\x00\x00\x00"
).hexdigest()


def _plan(store, actor, principal, secret, batch, resolve):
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
    if resolve:
        if not birthday_conflict(diff, device, office):
            raise StaleReview("The selected birthday conflict has changed")
    elif diff.decision is not Decision.EXPORT or diff.to_android != (("birthday", office["birthday"]),):
        raise StaleReview("No supported conflict-free SimpleOffice birthday edit")
    if not device["birthday"] or not office["birthday"]:
        raise StaleReview("The initial export does not add or remove a birthday")
    return device, identity, existing, office["birthday"], payload, revision


def review_contact_export(root, actor, principal, session, secret, batch, *, resolve=False):
    _, _, _, birthday, _, revision = _plan(ContactStore(root), actor, principal, secret, batch, resolve)
    token = issue_review(secret, batch, actor=principal, session=session, target_revision=revision,
                         now=int(time.time()), purpose=_PURPOSE + (":birthday-conflict" if resolve else ""))
    return token, birthday


def authorize_contact_export(root, actor, principal, session, secret, batch, token, *, resolve=False):
    _, _, _, birthday, _, revision = _plan(ContactStore(root), actor, principal, secret, batch, resolve)
    confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                   now=int(time.time()), purpose=_PURPOSE + (":birthday-conflict" if resolve else ""))
    return birthday


def acknowledge_contact_export(root, actor, principal, session, secret, batch, token, observed, *, resolve=False):
    """Advance the common state only after the APK re-reads the exact new provider state."""
    store = ContactStore(root)
    with exclusive_file_lock(store.control / ".contacts-write.lock"):
        device, identity, existing, birthday, payload, revision = _plan(store, actor, principal, secret, batch, resolve)
        confirm_review(secret, batch, token, actor=principal, session=session, target_revision=revision,
                       now=int(time.time()), purpose=_PURPOSE + (":birthday-conflict" if resolve else ""))
        if observed != {**device, "birthday": birthday}:
            raise StaleReview("Android read-back did not match the confirmed edit")
        source = import_origin(secret, principal, batch.source, identity, observed)
        updated = {**existing, "source": {**existing["source"], **source}}
        payload["contacts"] = [updated if row is existing else row for row in payload["contacts"]]
        atomic_json_write(store.contacts_path, payload)
        store.history.record("contact_android_export_confirmed", actor, "contacts", updated["contact_id"], updated)

"""Birthdays remain dates; a missing year is not a guessed one."""
import re

from .contact_date_values import normal_birthday as normal_birthday
from .contact_property_values import property_values


def birthday_display_contact(contact):
    """Format legacy dates for display without rewriting the saved contact."""
    fields = contact.get("fields", {})
    original = fields.get("birthday")
    birthday = normal_birthday(original)
    if not birthday or birthday == original:
        return contact
    return {**contact, "fields": {**fields, "birthday": birthday}}


def birthday_conflict(left, right):
    left, right = normal_birthday(left), normal_birthday(right)
    return bool(left and right and (left[-5:] != right[-5:]
                or (not left.startswith("--") and not right.startswith("--") and left != right)))


def birthday_match_keys(fields, *, allow_email=True):
    keys = set()
    if allow_email:
        for raw in property_values(fields, "email", "EMAIL"):
            value = raw.casefold()
            if "@" in value:
                keys.add(("email", value))
    # Preserve the existing primary-phone signal; supplementary phones are
    # not used here (shared household/business numbers can be ambiguous).
    phone = re.sub(r"[^0-9]", "", str(fields.get("phone", "")))
    if len(phone) >= 7:
        keys.add(("phone", phone))
    return keys


def conflicting_birthdays(item, visible):
    """Visible review hints only, never proof of identity or a merge decision."""
    return _conflicting_birthdays(item, visible, {})


def _conflicting_birthdays(item, visible, keys_by_id, limit=None):
    fields = item.get("fields", {})
    source_date = normal_birthday(fields.get("birthday"))
    if not source_date:
        return []
    keys = _contact_keys(item, keys_by_id)
    if not keys:
        return []
    result = []
    for other in visible:
        if (other["contact_id"] != item["contact_id"]
                and not keys.isdisjoint(_contact_keys(other, keys_by_id))
                and birthday_conflict(source_date, other.get("fields", {}).get("birthday"))):
            result.append(other)
            if limit is not None and len(result) >= limit:
                break
    return result


def _contact_keys(item, keys_by_id):
    contact_id = item["contact_id"]
    if contact_id not in keys_by_id:
        keys_by_id[contact_id] = birthday_match_keys(item.get("fields", {}))
    return keys_by_id[contact_id]


def birthday_warning_ids(visible, *, keys_by_id=None):
    """Compute review hints in bounded linear passes; cached keys stay local."""
    if keys_by_id is None:
        keys_by_id = {}
    groups = {}
    contacts = []
    for item in visible:
        fields = item["fields"]
        value = normal_birthday(fields.get("birthday"))
        if not value:
            continue
        keys = _contact_keys(item, keys_by_id)
        known = not value.startswith("--")
        contacts.append((item["contact_id"], keys, known))
        for key in keys:
            days, dated = groups.setdefault(key, (set(), set()))
            days.add(value[-5:])
            if known:
                dated.add(value)
    return {contact_id for contact_id, keys, known in contacts
            if any(len(groups[key][0]) > 1 or (known and len(groups[key][1]) > 1) for key in keys)}


def birthday_review_page(visible, page, review_only, page_size=50):
    """Build the authenticated contact list page without changing contact data."""
    keys_by_id = {}
    warnings = birthday_warning_ids(visible, keys_by_id=keys_by_id)
    shown = [item for item in visible if not review_only or item["contact_id"] in warnings]
    last = max(1, (len(shown) + page_size - 1) // page_size)
    page = min(max(1, page), last)
    rows = [(item, _conflicting_birthdays(item, visible, keys_by_id, limit=5) if item["contact_id"] in warnings else [])
            for item in shown[(page - 1) * page_size:page * page_size]]
    return rows, page, last, len(warnings)

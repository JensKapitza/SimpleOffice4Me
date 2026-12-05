# Groupware migration imports (first slice)

The existing calendar and contact pages now support importing a Netcup/SOGo
address-book LDIF and choosing an owned target calendar for ICS. No new mail
transport, external connection, scheduled job, DNS change or production migration
is part of this change.

## Calendar

Create the target calendar in the existing calendar collection section, choose
it in the ICS import form, check the file, and explicitly import it. An explicit
target is owner-only. Imported UID matching is scoped to the target; existing
DAV resources and deleted/moved resources are not overwritten. Updates to the
same previously imported UID are intentional. The DAV sync journal is updated
using the existing collection mechanism. Invitations are not sent. Existing
programmatic callers without an explicit target retain their previous behavior.

All-day VEVENTs retain their calendar dates on import, edit and export, without
becoming midnight appointments. A DATE event without an end or duration is one
day; explicit end dates are exclusive, and day/week durations are respected.
See [RFC 5545 §3.6.1](https://www.rfc-editor.org/rfc/rfc5545.html#section-3.6.1).
Timed VEVENT imports preserve an explicit duration as an end time. Weeks and
days use the calendar's local dates; hours, minutes and seconds are elapsed
time, including across daylight-saving changes. Conflicting DTEND and DURATION
are rejected. This does not imply full round-trip fidelity for recurring series
or custom VTIMEZONE definitions.

The preview is a compatibility hint, not a simulation of every import operation.
The existing 1 MiB / 200-series / 1000-component limits remain in place. Tasks,
custom VTIMEZONE definitions and complex recurrence data need separate validation.
Backup first and import into a new empty calendar if possible.

## Contacts

From the existing contacts import section, enter a stable source-address-book
name, select an LDIF file, and use Check file before importing. The preview
does not call the contact store or write contacts. The import uses the existing
vCard validation, field handling, revision history and ownership controls.
The original LDAP attributes are retained as bounded X-LDIF extensions; mapped
fields include names, email, phone, organization, addresses, notes and supported
embedded photos. The source name becomes a contact group, not a separate
CardDAV address book. Stable identities derive from user, source name and DN.
Re-import of the same identity updates it; renamed DNs or source names produce
new identities. No email-based automatic merging is done.

Limits: 16 MiB, 1000 records, 100 displayed preview rows, 32 MiB converted data.
Unsupported binary attributes, distribution lists, credential/change records,
external-value URLs and unsafe oversized raw fields are rejected rather than
silently discarded. Original LDIF and preferably CardDAV/vCard exports should
be retained. Individual contact-schema validation occurs on actual import.
The existing vCard importer validates records before individual writes; it is
not an all-or-nothing transaction and failures during writes require review.

## Tasks (VTODO)

Use the iCalendar task import in the existing Tasks page, selecting an active
owned list. The file may contain VEVENTs; the preview counts them but only
VTODOs are migrated. The 1 MiB / 200-task limit applies. Each VTODO is parsed
with the existing CalDAV parser. The task store validates the whole batch,
writes it once and updates its normal DAV sync journal. Identical previously
imported source resources are skipped; changed, deleted or pre-existing UID
conflicts block the entire commit. Nothing is overwritten. No invitations are
sent and foreign SimpleOffice project/contact/document IDs are rejected until
explicit mapping exists. VTODO recurrence exceptions are rejected; custom
timezones and normalized task fields require real-data roundtrip verification.

## Tests and follow-up

Regression tests cover scoped calendar UID handling, sync journal, owner checks,
DAV UID conflicts, LDIF base64, folding, source groups, stable identities,
retained attributes and rejection of unsupported inputs. VTODO tests cover preview, atomic batch commit, sync journal, duplicate and conflict handling. Live SOGo roundtrips,
multi-address-book CardDAV, advanced VTODO recurrence exceptions, IMAP mailbox copy and a
cross-module migration report remain separate follow-up work. No SMTP changes.

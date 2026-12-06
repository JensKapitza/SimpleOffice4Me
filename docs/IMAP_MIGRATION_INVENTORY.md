# IMAP migration inventory

The existing IMAP account page has a read-only migration preflight. Configure
the old mailbox and optionally the new one as owned mail accounts. Explicitly
select both, check the inventory, or request a JSON report. Re-enter passwords
only if needed; the existing encrypted secret store and certificate-verified
IMAP login are reused. The report never includes credentials. On the results
page, “Download this report (JSON)” saves exactly the displayed check, including
its original timestamp, without contacting either mailbox again. The direct
JSON action on the account page explicitly performs a fresh check and remains
available without JavaScript. In the comparison view you can hide exact
matches with equal counts. Missing folders, failed checks, suggested mappings,
unequal counts and additional target folders remain visible. This view
filter does not change the report or its download. No server-side report
storage is added.

The inventory uses LIST and STATUS (MESSAGES, UNSEEN, UIDVALIDITY, UIDNEXT)
only. It distinguishes selectable and non-selectable folders and explicitly
reports rejected, interrupted or unchecked counters. A STATUS response is
accepted only for the requested mailbox; unrelated responses are ignored and
missing, incomplete or ambiguous matching counters are reported as invalid,
even if another reply for the same mailbox contains all counters. Unparseable
STATUS rows invalidate the counter result rather than being silently dropped.
Single mailbox-name literals in the standard imaplib tuple-plus-trailing-line
format are supported for LIST and STATUS. Their declared byte length, printable
ASCII wire encoding (modified UTF-7), and response boundaries are checked before
normal mailbox validation. Malformed, nested, non-ASCII, or oversized literals
(over 4096 bytes) remain unsupported and fail closed. LIST attributes
`\NonExistent` and `\NoSelect` both mark non-selectable names (RFC 5258, section 3);
these names are retained in the report but not counted or queried. An unsupported
LIST reply fails closed. The hierarchy delimiter is one printable ASCII character
(with IMAP quote/backslash escaping decoded) or case-insensitive NIL; empty
quoted, multi-character, invalid escape and nonprintable delimiters invalidate
the entire inventory before STATUS is requested. Mailbox names in LIST and STATUS must round-trip
through the existing modified UTF-7 encoder without loss, with valid quoting;
malformed names (including non-ASCII wire bytes) are rejected. Only ASCII INBOX
is case-insensitive. Standard STATUS message counters are unsigned 32-bit;
UID counters must additionally be nonzero. Limit: 250 folders per account, 30 seconds for the STATUS phase
per account; a failed connection may still take the existing login timeout.
After a failed LIST or interrupted STATUS command the connection is closed
locally without issuing another IMAP command. If normal LOGOUT fails, the
transport is also closed locally. Previously checked counters remain visible;
remaining folders are explicitly unchecked. Counts can change while mail arrives. No periodic polling is started.

Exact names (case-insensitive INBOX only) are matched first. A unique advertised
SPECIAL-USE folder role is merely a mapping suggestion, not an automatic move.
Other folders are reported as missing or additional. Different hierarchies,
provider-specific labels and ambiguous roles require manual mapping.

This is inventory and comparison, not content verification or a migration
engine. Use a dedicated migration tool such as imapsync, preserve independent
original EML/Maildir backups, repeat the comparison, and verify messages,
attachments, timestamps and flags separately. No server-side APPEND, COPY,
STORE, CREATE, DELETE, EXPUNGE, SMTP, Sieve activation or DNS actions are
implemented or triggered here. Existing accounts with legacy plaintext secrets
can undergo the normal local credential encryption upgrade when accessed.

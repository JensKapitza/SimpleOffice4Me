# Lossless contact bulk import (open target, not a feature-complete claim)

## Problem
Android contact import reportedly omits fields and requires pressing Continue approximately every 20 entries. Change history exposes raw keys such as vcard_000_tel and last_name. Investigate shared backend and all clients; root cause not yet verified.

## Implementation checklist
- [ ] Parse all contacts in vCard 2.1/3.0/4.0, including folded lines, encodings, repeated properties, groups and parameters.
- [ ] Preserve every field: names, all phone numbers, emails, addresses, labels, dates, notes, organizations, URLs, photos, categories and custom/unknown properties. Preserve original property data for lossless export even if UI cannot display it. Avoid overwriting repeated values.
- [ ] Use shared import logic across Android, web and desktop. Inspect existing schema and migrations; preserve existing contacts.
- [ ] One confirmation starts the entire import; automatically process all batches/pages until exhausted. No manual Continue every 20 entries. Provide progress, cancellation and safe retry/resume without duplicates.
- [ ] Detect duplicates using reliable identifiers and explicit merge policy; never silently discard conflicting fields or overwrite unrelated contacts.
- [ ] Report imported, updated, skipped and failed records with actionable errors; continue past malformed individual records where safe. Never report success for silently dropped fields. Avoid logging private contact data.
- [ ] Show localized human-readable field labels and timestamps in change history, including repeated properties.

## Acceptance tests
- [ ] Import fixtures for all three vCard versions, repeated fields, unknown properties, photos, Unicode, encodings and malformed records.
- [ ] Import 10,000 synthetic contacts with one confirmation, including boundary cases 20/21 and multiple pages; verify exact counts and no missing fields.
- [ ] Verify semantic import/export/reimport equivalence including unknown fields and parameters; preserve original unsupported data.
- [ ] Verify duplicate handling, interrupted import and retry, authorization and tenant isolation.
- [ ] Verify Android, web and desktop behavior and run required CI checks on the final commit.

Do not merge until implementation and regression tests are complete and required checks pass. This document is a task specification, not an implemented fix.

## Partial implementation: repeated targets in a vCard file

The existing shared file-import preflight now rejects multiple records mapping to the same nonempty local contact ID before any contact write, including collisions between a URI UID and its mapped local ID. The error identifies the record number without exposing UID or contact values. Identical repeated UIDs are also rejected rather than silently discarded or counted as separate successful imports. Distinct records and records without a UID remain eligible. The existing behavior for a single record targeting an already stored UID, CardDAV, and Android batch confirmation is unchanged; explicit merge policy and automatic batch processing remain open.

## Partial implementation: repeated category and group properties

Multiple CATEGORIES and X-SIMPLEOFFICE-GROUP properties in one card now accumulate their values rather than replacing earlier lines. Existing metadata normalization, deduplication and the 100-value limit are retained. Empty lines do not erase earlier values in the same card; an explicitly empty group list still clears existing groups on the normal full update path. Original property parameters and values beyond the existing metadata limit are not yet preserved by this change. Android batch processing remains open.

## Partial implementation: explicit rejection of unretainable raw properties

The shared parser rejects an additional property if the existing raw-property safety filter would truncate or discard it. In bulk file import this happens during preflight, before any contact writes. The existing 4,000-character non-photo raw-line limit, separate embedded-photo limit and export filtering remain unchanged; this is an explicit failure instead of silent loss, not an increase of supported property size. Whitespace normalization, first-value labels and Android batch processing remain open.

## Partial implementation: authorization preflight for file imports

The existing file import now parses and validates each card once and checks all explicit target IDs against the current contact store while holding the existing contact write lock. A later inaccessible or read-only target no longer leaves earlier contacts created or updated. The error names only the record number. Manager-authorized updates and UID-less contacts remain supported. A single schema snapshot is used for the batch; writes and history still occur per contact under the lock, so storage/history failures can still leave partial progress and large files hold the write lock longer. This is not a transactional rollback, conflict-merge policy, Android batch automation or resumable import.

## Partial implementation: Android foreground bulk mode

The existing native contact preview offers an explicit bounded import window for the selected account, plus a one-page import or deliberate skip. Native fields are limited to name, phones, emails and one unambiguous birthday; addresses, photos, notes and organisations are not imported. A potentially over-limit next page remains untouched until the user reviews and explicitly starts the next window. Each page uses the existing server review and commit, with the original first-page approval and a fresh review for each subsequent page. New contacts only; linked and archived identities are not recreated or changed. The foreground worker checks permission, session and enrollment and stops on a stale page, invalid receipt, failure, cancellation or the bounded 10,000-record window limit. Empty/skipped-only pages advance without a write. Cumulative created, linked and skipped counts and birthday conflicts are displayed between pages and on completion; after an error the displayed counts cover earlier completed pages, and the last request may need reconciliation. Starting a new import uses existing source identities for deduplication; there is no persisted resume cursor, whole-account snapshot, whole-run rollback or guarantee that concurrent source changes are included. Current field and per-request byte limits still apply. Host-Java tests exercise the paging state with 10,000 synthetic records, and authenticated synthetic HTTP tests cover multiple reviewed pages, retries, linked/foreign identities and revoked access. Actual Android provider, native UI and 10,000-contact end-to-end device acceptance remain open.

## Partial implementation: UTF-8 signature in multi-card files

The shared file splitter accepts one UTF-8 byte order mark at the very beginning of the decoded file, without altering Unicode characters within contact properties. Stray content between cards and incomplete records still fail before writing. This does not add other character encodings or vCard 2.1 support.

## Partial implementation: bounded-time unfolding of long properties

The shared vCard 3.0/4.0 unfolding helper accumulates continuation fragments and joins each logical line once, rather than repeatedly copying a growing string. It rejects empty continuation fragments and continuations without a preceding nonempty physical line (RFC 6350 section 3.2). Exactly one folding whitespace character is removed; remaining whitespace and Unicode stay intact. The existing per-card 16 MiB byte limit and downstream photo, raw-field, permission and export checks remain unchanged. This does not add vCard 2.1, raise storage limits, or certify end-to-end photo import.

## Partial implementation: quoted parameters in CardDAV matching

Raw-property matching now finds the value delimiter outside quoted parameters and only sorts complete parameter tokens. Distinct quoted labels containing colons or semicolons no longer collapse into the same signature, preventing an unrelated custom property from being discarded on a CardDAV update. Existing case normalization, export selection, authorization and property limits are unchanged. This does not yet preserve the first standard property's original parameters or guarantee all vCard roundtrips.

## Partial implementation: case-sensitive parameter values in CardDAV matching

Property, group and parameter names remain case-insensitive, and known token parameters (TYPE, VALUE, LANGUAGE, CALSCALE, ENCODING, CHARSET) retain case-insensitive matching. Other parameter values are conservatively compared verbatim, including SORT-AS, GEO/TZ URIs and unknown extension labels. This avoids collisions that previously discarded unrelated custom properties, including Unicode uppercase expansions. Unknown case-insensitive extensions may consequently be retained as separate properties rather than overwritten; no export or authorization rules or size limits change. This is not a full semantic vCard parameter parser. See RFC 6350 sections 3.3 and 5.9.

## Partial implementation: trailing whitespace in retained raw vCard properties

Preserve trailing spaces and tabs in retained raw properties during normalization, storage, field patches and export, rather than silently trimming their values. Ordinary contact fields and UID normalization remain unchanged. The import preflight compares the complete unfolded property with the safe retained line, so whitespace no longer hides a property exceeding the existing 4,000-character limit. Existing line-break, property, export and authorization guards remain in place. This does not yet preserve trailing whitespace in canonical first fields or ensure all client edits preserve raw fields. Two isolated Python method regressions passed after the change; full store roundtrip and oversize preflight tests require hosted CI.

## Partial implementation: repeated website properties

The shared vCard 3.0/4.0 parser keeps the first URL as the canonical website (previously the last URL won), preserving subsequent URL content lines, groups and parameters as raw properties. Both primary and additional URLs follow the existing website export policy, not the unknown-properties policy. Oversized secondary values fail the existing raw-property preflight rather than being silently dropped. Three isolated parser/policy regression methods passed after the change; the full store roundtrip test is added but not locally executed. Primary URL parameters, other repeated canonical properties, vCard 2.1 and complete client-side acceptance remain open. No URL is fetched.

## Partial implementation: repeated nickname, title, role and note properties

The shared vCard 3.0/4.0 parser keeps the first NICKNAME, TITLE, ROLE and NOTE property in its existing canonical field and retains additional complete lines with group and parameters. Additional properties obey the same respective field export policy as the primary value, including preservation when hidden from CardDAV. Overlong additional lines are rejected instead of truncated. Three isolated Python regression methods passed; the full store roundtrip is added but awaits hosted CI. The first property's parameters, empty canonical values, other properties and full client acceptance remain open.

## Partial implementation: repeated organization properties

The shared vCard 3.0/4.0 parser keeps the first ORG in the existing company and department fields and retains subsequent complete ORG lines, including group, parameters and subordinate units. Secondary ORG lines are exported only when both company and department are released; if either is hidden, CardDAV omission must not delete them. The canonical department is also preserved on an update when company is hidden, because no ORG was visible. The company-only export continues to redact the canonical department. Oversized secondary lines fail the existing raw-property validation rather than being truncated. This intentionally does not yet retain the first ORG's parameters or third and subsequent components, or solve empty primary values. Four isolated parser/export/preservation regression methods passed; the full store roundtrip is added but needs hosted CI.

## Partial implementation: exact raw-property matching before replacement

CardDAV updates now reserve exact retained raw-property occurrences before pairing unmatched occurrences by normalized signature. An omitted unknown value is no longer discarded merely because a different unchanged property with the same header appears earlier in the incoming list. Duplicate occurrences are counted individually; released standard properties can still be removed and remaining same-signature values can still be replaced. If several unmatched values share a signature, pairing remains ambiguous and follows the existing order; this is not a general conflict-resolution policy. Existing raw-property validation and field export rules are unchanged. Three isolated Python regression methods passed after the change; the full store regression awaits hosted CI.

## Partial implementation: vCard 3.0 VERSION placement

The shared validator accepts a single VERSION:3.0 property anywhere inside the card as permitted by RFC 2426 sections 3.6.9 and 4. It moves only that envelope property to index 1 in the parsed line list, preserving the order and text of all contact properties for the existing file-import and CardDAV consumers. Version 4.0 still requires VERSION immediately after BEGIN:VCARD (RFC 6350 section 3.3); missing/duplicate/unsupported versions, missing FN and nested envelopes remain rejected. Four isolated regression methods on the exact shared helper passed. Full store/HTTP and client acceptance remain open; vCard 2.1 and other legacy encodings are not added.

## Partial implementation: ambiguous raw-property replacement

After reserving exact occurrences, the shared CardDAV matching helper now pairs a remaining signature only if exactly one stored and one incoming occurrence remain. Ambiguous replacements do not arbitrarily remove protected or unknown existing raw values. The existing ContactStore deletion policy for released standard properties is unchanged. Ambiguous edits may retain both old and new values until explicit conflict resolution; replaying the same incoming value does not create another copy. Five focused helper tests passed locally on the exact module, including multiplicity and replay; the added full Store roundtrip requires hosted CI. This is not a complete conflict-resolution UI or a new access policy.

## Partial implementation: reject malformed interior envelope properties

The shared validator rejects BEGIN or END properties inside an otherwise complete card, including malformed, grouped, parameterized and folded markers, rather than allowing the contact parser to silently skip them. vCard 4.0 requires its exact unadorned VERSION:4.0 line as specified by RFC 6350 section 3.3; vCard 3.0 retains its existing VERSION placement compatibility. Ordinary grouped properties, extension names and literal text values remain unchanged. This is validation before existing file-import preflight and CardDAV writes, not full vCard 2.1 or grouped vCard 3.0 envelope support. Three focused Python regression methods passed on the exact shared helper; full store/HTTP and client CI remain separate.

## Partial implementation: grouped vCard 3.0 envelope markers

The file splitter and single-record validator recognize optional ASCII alphanumeric/hyphen groups on the outer BEGIN and END markers as permitted by RFC 2426 section 4. The original property order and text remain intact (apart from existing VERSION normalization). The 4.0 validator still rejects grouped markers, and nested or malformed structural properties fail before storage. Folded ordinary values do not become record boundaries. This does not add folded outer-marker support in the file splitter, preserve envelope group labels on export, or add vCard 2.1. Four isolated regression methods on the exact shared helper passed; full Store and client acceptance remain open.

## Partial implementation: folded outer envelope markers

The file splitter now detects record boundaries only after assembling each complete logical line, keeping original physical lines in the returned records (with the existing CRLF normalization). Folded grouped vCard 3.0 and ungrouped 4.0 envelopes agree with single-card validation; grouped 4.0, nested starts and malformed continuations remain rejected by the splitter or existing validator before any write. An empty continuation after an apparent end is no longer silently discarded. Five focused regression methods passed on the exact helper; full Store/HTTP/client acceptance and vCard 2.1 remain open.

## Partial implementation: raw property delimiter validation

The shared raw-property safety filter now uses the same quote-aware value delimiter as the vCard import parser. A stored legacy raw property with a colon only inside a quoted parameter is not emitted into a malformed export; its stored value is not rewritten or deleted by export. Valid quoted parameter values, empty property values and the existing structural, size and release guards remain unchanged. This is an export/validation safeguard, not a repair of legacy stored data or a complete parameter grammar validator. Three focused Python regression methods passed in an isolated excerpt harness; the added store export/reimport regression requires hosted CI.

## Partial implementation: repeated formatted names

The shared vCard parser keeps the first FN as the canonical display name and retains subsequent complete FN properties with their group and parameters. Additional formatted names follow the display-name release, not the unknown-properties release. When the display name is hidden, the exported card has exactly one empty required FN placeholder; omitted hidden additional names are retained on CardDAV updates. Additional values exceeding the existing raw-property limit are rejected. The first name's original parameters, selection by PREF, structured-name components, and vCard 2.1 remain open. Two focused parser regression methods passed in an isolated CPython excerpt with a stubbed envelope boundary; full export, DAV and store tests are added and require hosted CI.

## Partial implementation: property identifier and delimiter validation

Validate the complete optional ASCII group and property identifier (RFC 2426 section 4 and RFC 6350 section 3.3), rather than treating a malformed group or Unicode case expansion as a standard property. The shared envelope preflight rejects malformed identifiers and missing unquoted value delimiters before contact writes; valid grouped properties, quoted parameters and empty values remain unchanged. The existing raw export guard uses the same property-name helper and therefore also rejects malformed identifiers. No changes to permissions, property-size limits or persisted data. This is not a full parameter grammar validator or vCard 2.1 implementation. Three focused regressions and three existing envelope tests passed on the exact helper module; full Store/client CI remains pending.

## Partial implementation: literal envelope text in retained properties

The raw-property validator rejects actual BEGIN/END property names (including grouped or parameterized variants) and embedded CR/LF, rather than rejecting a literal BEGIN:VCARD or END:VCARD substring inside an otherwise valid property value or quoted parameter. This prevents a false import rejection and export omission for ordinary extension values and additional notes. Field permissions, size limits and the shared envelope preflight remain unchanged. Two focused Python regression methods on an isolated validator/helper excerpt passed after the fix; a full file-import/export/reimport test for versions 3.0 and 4.0 requires hosted CI.

## Partial implementation: control characters and literal envelope text

Shared vCard 3.0/4.0 preflight and raw export reject ASCII control characters other than horizontal tab within a logical content line (RFC 6350 section 3.3). Escaped newlines, valid folding, Unicode and literal BEGIN:VCARD/END:VCARD values remain supported. Legacy raw fields containing disallowed controls remain stored but are not emitted; CardDAV omission cannot delete them, even if a numbered slot is reused. Two older regression fixtures are corrected to distinguish valid marker text from actual envelope properties and typed FN release; bulk rejection retains the oversized case and adds actual structural and control violations. No change to release or size policy. Four isolated Python excerpt tests passed, including a preservation check with the matching boundary stubbed; hosted full-store and client verification remain open.

## Partial implementation: separate UID identity from raw properties

The canonical vcard_uid field is not a complete content line. URI UIDs (including a scheme that happens to match a property name) are exported only as UID, not as spurious raw properties, and cannot be interpreted as embedded contact photos. CardDAV updates that omit UID preserve the stored external identity; an explicit incoming UID retains the existing replacement behavior without preserving the old identity as a raw property. No change to object authorization, local resource IDs, photo decoding or release policies. Four focused Python excerpt tests passed after the fix; full store roundtrip, conditional update and photo selection regressions are added and await hosted CI.

## Partial implementation: retain non-exportable legacy raw properties on DAV updates

Stored raw properties that cannot be emitted unchanged (including oversized lines, malformed delimiters and invalid name slots) are excluded from export and matching, not silently truncated. CardDAV omission preserves their exact stored values even when a numbered slot is reused; an invalid name slot is not promoted into an exportable FN slot during collision resolution. Existing deletion behavior for valid released standard properties remains unchanged. This does not repair malformed historical data or expose hidden properties. Three focused Python regression methods passed in an isolated excerpt harness; a full store/DAV/export/replay regression is added and requires hosted CI.

## Partial implementation: quoted address type parameters

Address classification now shares the existing quote-aware property-header tokenizer. Quoted TYPE tokens and comma-separated lists preserve home/work classification; text inside a quoted extension cannot be mistaken for an independent TYPE parameter. Canonical address components, existing work-over-home precedence, address release rules and storage limits are unchanged. The exporter still emits canonical home/work/other labels, not the original ADR parameter text; preservation of all original address parameters remains open. Two isolated Python address-label regressions passed after the change (five failing subcases before); full Store roundtrip and signature regressions added and await hosted CI.

## Partial implementation: structured-name additional components

The first N property keeps its encoded additional names, honorific prefixes and suffixes (including escaped separators, list separators, whitespace and later components) in a dedicated local field. Export reconstructs one N from the current canonical first and last names plus the retained tail, only when the existing name release is enabled. Hidden name components survive CardDAV omission; visible name updates can replace or remove them. A second N (single-cardinality property) and tails exceeding the 4,000-character retained-value limit fail preflight rather than silently replacing or truncating data. Invalid stored tails are not exported or interpreted as generic raw properties or photos. No new release or migration, no backfill of previously lost data. Original N parameters and the original encoding of the first two components, vCard 2.1, and full client acceptance remain open. Four focused isolated Python checks passed after the change; the full store tests require hosted CI.

## Partial implementation: duplicate birthday rejection

The shared vCard 3.0/4.0 envelope preflight now rejects multiple BDAY properties, including grouped, parameterized, case-insensitive and folded variants, before the file import or DAV write can silently replace the first birthday. One BDAY or no BDAY remains valid; unrelated text containing BDAY is unchanged. This follows the single-cardinality birthday field and does not change birthday formatting, field release or stored data. Two isolated Python regression methods passed (one of two before, ten failing subcases); a full-store preflight regression is added and requires hosted CI. Existing vCard 2.1, original parameters and client acceptance remain open.

## Partial implementation: repeated scalar SimpleOffice extensions

The shared contact parser rejects a repeated mapped X-SIMPLEOFFICE scalar field (including grouped, parameterized, folded and case-insensitive occurrences) before the file import or DAV write can silently replace its first value. Each mapped field is stored in one canonical slot, so the parser explicitly reports unretainable multiplicity rather than exporting a second value through a different release policy. Repeated groups, phones, emails and unknown properties keep their existing handling; the first empty phone/email still occupies the canonical slot. No changes to permissions, exports or stored data. Two isolated Python excerpt tests passed after the change (one of two before, 104 failed subcases); full file and DAV no-write regressions require hosted CI. Lossless support for multiple mapped scalar values remains open.

## Partial implementation: primary organization hierarchy

The first ORG property now retains the encoded organizational units after company and department, including escaped delimiters, whitespace and explicitly empty trailing components, in a dedicated local field. Export reconstructs one ORG from the current company and department and that suffix only when both releases are enabled. The suffix is not emitted through unknown-property or photo handling. CardDAV omission preserves the hidden hierarchy and malformed non-exportable stored suffixes; visible valid updates may replace or remove it. The existing 4,000-character retained-value limit applies, with explicit failure before writes. No change to object authorization or existing contacts, no backfill, and no preservation of the first ORG header parameters or original encoding of the first two components. Local helper excerpt checks passed; full parser, store and client acceptance requires hosted CI.

## Partial implementation: address component cardinality

The shared vCard address parser accepts up to seven structured components, keeping existing tolerance for omitted trailing empty components. A property with more than seven components (including an extra empty one) now fails explicitly instead of dropping the excess; escaped semicolons are not component delimiters. This rejects input outside the current seven-component storage schema before file-import or CardDAV writes without changing field release policies or existing addresses. Two isolated Python excerpt tests passed after the change (one of two before, three failed subcases); full parser and store no-write regressions require hosted CI. Original ADR headers, comma-list structure and extended address components are not supported losslessly by this change.

## Partial implementation: UID line breaks before normalization

The shared parser rejects decoded line breaks at any position in a UID before trimming surrounding whitespace. Previously an escaped leading or trailing newline could be silently stripped and turn an invalid UID into an existing local identity. File preflight and CardDAV use the same validation; ordinary surrounding spaces and literal escaped backslashes retain existing semantics. No changes to stored identities, authorization, or merge policy. Two isolated Python excerpt tests passed after the change (one of two before, eight failing subcases); full parser and store no-write regressions require hosted CI.

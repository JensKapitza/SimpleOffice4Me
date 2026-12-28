# Verified folder import recovery

First independently reviewable part of #1421. The existing authenticated
folder upload, document store and storage adapter remain the single entry
point. A retry of an interrupted multipart import is confirmed only when
the actor-scoped destination and both SHA-256 and byte count agree with the
stored copy and catalog metadata. Legacy V1 document metadata does not contain
an explicit size: the byte count is checked against the verified StoragePort
copy result, and any present catalog size must also agree. The verified size
is returned for inbox completion without changing legacy metadata. The required source-folder provenance must
also be present in persistent metadata. An identical replay does not rewrite
already confirmed provenance or discard additional metadata. Incompatible
source identities are conflicts, not new imports.

If bytes were saved but provenance could not be written or read back, the
batch reports an incomplete, retryable import rather than a false success.
The stored bytes are retained. The client can retry with the same import ID
and same files; the existing verified copy is reused and its missing origin
repaired. A different file is not substituted or overwritten. A batch without
a stable client import ID cannot automatically resume at the previous
destination; inspect the saved documents before repeating it.

If the incoming replay stream cannot report its position, be read or be
rewound, the existing retryable incomplete-import response is used rather
than an unhandled server error. The failed file is not acknowledged, and
no provenance is written for it. Other files retain the normal batch
semantics. Diagnostics contain the exception type only; a byte mismatch
remains a conflict rather than an I/O failure.

Each folder-import document now also retains its validated source-relative
file path and original basename in `folder_import_origin`. The time of
first indexing, where available and timezone-aware, is recorded as
`imported_at`; a retry preserves the recorded time, even if the current
document's first-seen field changes. Missing/invalid legacy times are not
invented. Flat imports retain the file provenance but do not acquire a
Smart View folder identity. A conflicting recorded filename or source
file path is not silently rewritten. No absolute host path is collected.

Browser folder imports additionally send an optional, bounded per-file
`source_modified_ms` manifest in the same order as the uploaded files.
The server accepts integer Unix milliseconds (UTC years 0001 through
9999) or null; missing manifests remain compatible with older clients.
These are client-reported modification times, not verified server times,
and are stored only as provenance, never used to set storage timestamps,
authorize operations or replace content hashes. A replay can backfill a
previously missing value, but a different reported value for the same
import ID and path is a conflict, not an overwrite. A new import ID
records a separate occurrence. The native Android SAF client also sends the manifest in the same order as
each multipart batch. It reads the optional provider modification time into
its temporary inventory, keeps unknown, non-integer or out-of-range values
as null, and retries the provider query without the optional column if the
projection is rejected. Retries within the inventory keep the original
reported time. A new scan after an app restart may report changed metadata;
the server's existing replay checks still reject incompatible known times.
The timestamp remains untrusted provenance and is not proof that the bytes
were unchanged.

The catalog is read again after verifying the stored and incoming bytes.
A changed document identity, destination, hash, or known byte count prevents
replay confirmation, even when the previous snapshot already contained the
correct origin. The persistent provenance readback must still describe the
same document and content; a newly present size must also agree with the
verified byte count on replay. Unrelated metadata edits are retained.
These checks detect changed catalog snapshots; they do not make catalog
updates and storage operations a single transaction.

This is not yet a full folder migration or watched-directory service.
The plain and encrypted V2 blob stores currently allocate separate physical
chunk IDs, and V1 retains separate files; hashing is not physical
deduplication. Reusing the existing storage authority safely across import
occurrences remains open, as do aggregated
occurrence history, OCR/metadata conflict resolution, preview and the
four verified post-processing strategies in #1421. No source file is
moved, renamed or deleted by this change.

Malformed JSON path and source-identity manifests, including integer parsing
limits or excessive nesting rejected by the JSON decoder, return the existing
validation error before any document is stored. The batch is not retryable
until its manifest is corrected; valid and omitted optional identities retain
their previous behavior.

A batch cannot use a file destination as an ancestor directory of another
file. This is checked before inbox or storage operations, in either upload
order, using the same case-insensitive, slash-normalized path identity as
duplicate-path validation. Shared directories and similarly named siblings
remain valid. This initial preflight covers a single multipart batch. Resumable uploads
also reserve path identities across batches as described below.

Folder-import paths with trailing Unicode whitespace in a segment are rejected
before storage. The shared storage location strips surrounding whitespace;
accepting such paths could otherwise change the destination while retaining a
different original name in the provenance, breaking replay. Interior whitespace
and ordinary Unicode characters are preserved. Legacy non-folder upload
validation is unchanged. No source path is renamed or modified.

Case-equivalent directory prefixes must have identical spelling within a
batch, even if their child filenames differ. Otherwise case-sensitive
storage can split the tree while case-insensitive storage merges it,
and source-folder IDs can disagree. The existing Unicode casefold identity
is reused; the batch is rejected before storage rather than silently
renaming source directories. Distinct parent paths and consistently spelled
shared directories remain valid. The browser now checks the entire selected
folder before preview or upload, including paths in separate HTTP batches:
duplicate destinations, differently spelled case-equivalent directories
and file/directory ancestor collisions block the selection before any upload.
The user must correct the source paths and reselect; no automatic renaming
or source modification occurs. The browser approximates Unicode casefold; runtime Unicode versions may
still differ. Server validation remains authoritative.

For resumable uploads with a client import ID, the server now reserves
casefolded path keys, exact spellings, file/directory roles and root source
identities in a private per-import SQLite registry alongside the existing
batch settings. Only SHA-256 path digests, roles and opaque source identities
are recorded there. One transaction reserves the entire batch before any
inbox or document write. A conflicting later batch receives HTTP 409 with
zero stored files; unavailable control state returns a retryable HTTP 503.
Exact path replays remain allowed and still require existing content and
provenance checks. Reservations persist even after a failed upload; they
are not proof of stored content. A changed selection may require a new
import ID. Previously completed batches without registry entries are not
retroactively indexed; existing document storage and source files remain
untouched. Python Unicode version changes may affect casefold identities.
The registry is import control state, not physical deduplication or an
atomic transaction spanning multiple uploads. No change to read-only preview.

The first successful storage operation is also checked against the exact
requested destination and the catalog document ID, content SHA-256 and
any present size before provenance is written. The same check is repeated
after provenance readback, including a newly introduced size. A mismatch
is an incomplete, retryable import, not an accepted inbox item. This uses
the existing web compatibility adapters' SHA-256 version contract (V1,
shadow and authoritative V2), not the raw V2 catalog version identifier.
Legacy metadata without a size remains supported. The stored bytes are
retained; these snapshot checks do not make concurrent operations atomic.

Matching values alone are insufficient when the storage result is malformed.
First-import verification also requires a lowercase 64-digit hexadecimal
SHA-256 and a nonnegative integer byte count; a present catalog size must
be an integer, not a boolean or floating-point value. Legacy catalog entries
without a size are still supported. The partial-failure HTTP fixture models
the same storage/catalog contract as the real adapters.

The same strict byte-count contract applies to replays: a verified copy's
reported size and each present catalog size must be nonnegative integers,
not booleans or floats (Python otherwise considers True equal to 1 and
False equal to 0). The checks cover the initial snapshot and both readbacks.
Missing legacy size remains supported and the actual measured byte count
is returned. Equal hashes do not justify accepting malformed sizes; failed
verification does not acknowledge the import or overwrite the source bytes.

The authenticated document detail displays the saved folder-import provenance
under **Import source**, including for an import without a source-folder link.
It shows the original file name, relative source path, source modification time
and import time. Both times are labeled UTC; unknown values are shown as such.
Unix epoch zero is a known source modification time, not an unknown value.
Opening the detail does not create import history entries or activate an OCR
version. Provenance follows the document's existing view permissions and is not
added to public share views.

The display also validates saved provenance against the canonical import path
limits (UTF-8 byte length, segment and depth limits, NFC and portable names).
Malformed legacy metadata is not rendered or interpreted as a filesystem path;
the document remains unchanged and accessible under its usual permissions.

The folder-upload preflight now uses the same canonical relative-path
validator as the saved provenance display. In particular, ASCII DEL
(U+007F) in a directory or basename rejects the whole multipart batch
before inbox or storage operations, rather than importing a path that
cannot subsequently be displayed as provenance. Normalized Windows path
separators, interior whitespace and ordinary Unicode remain supported.
Existing documents and legacy flat-upload validation are unchanged.

An identical replay also refuses a conflicting recorded folder ID or source
folder name. These fields are derived from the validated source identity and
path; replacing them silently could change the associated Smart View or
discard contradictory metadata. Missing legacy fields are still backfilled
once, preserving unrelated metadata. A conflict leaves the existing origin
and original bytes unchanged.

A replay with an omitted modification-time manifest also validates any
previously stored modification time. Invalid legacy values (including
booleans, floats and out-of-range integers) are conflicts, not an
acknowledged replay. An explicitly null legacy value means unknown, just
like an omitted value, and may be backfilled by a valid reported time
(including epoch zero). A known valid value is preserved when the client
omits the time; a different known value remains a conflict. When missing
origin fields are backfilled, the readback must confirm the complete merged
origin, including a known omitted modification time and additional legacy
fields. A missing field is not an explicit JSON null; booleans, integers,
and floating-point values must retain their JSON type, even inside legacy
objects. Lost or changed values cause an incomplete, retryable import rather
than an acknowledgement. This detects a mismatching readback; it does not
make concurrent metadata updates atomic. No existing source bytes are modified.

The import clock now uses the same bounded timezone-aware UTC parser for
provenance recording and document detail. A first-seen timestamp that cannot
be represented in UTC (including offset overflow at year boundaries) or exceeds
64 characters is treated as unknown, not persisted as a new import timestamp.
An already recorded legacy value is retained unchanged; retry time is never
substituted. Valid offsets and UTC boundary values remain supported.

For legacy folder provenance with no `imported_at` field, the authenticated
detail uses the document's original indexed `first_seen_at`, exactly as replay
recovery does. Explicit null or invalid origin timestamps remain unknown; a
valid recorded origin timestamp takes precedence. The display never substitutes
the last access time or writes a missing field back to the document.

Folder-upload preflight additionally rejects Windows device aliases (including
superscript COM/LPT digits, CONIN$, CONOUT$ and spaces before a device-name
extension) and Windows-forbidden filename characters in every destination
segment. The portable destination policy is applied on every host before
inbox/storage operations, with no silent renaming. Existing POSIX provenance
remains displayable, and legacy non-folder uploads are unchanged. Retrying
an older folder manifest containing a now-rejected name requires correcting
the source selection; existing documents and original bytes are not changed.

## Importvorschau mit Chargenmetadaten

Vor dem Speichern kann eine Ordnerauswahl über „Ordnervorschau“ schreibfrei
geprüft werden: `POST /documents/upload/preview` validiert dieselben Manifeste
wie der Import, hasht die Dateien im Stream und meldet je Datei Name, Pfad,
Größe, Änderungszeit, SHA-256-Kürzel und Duplikatstatus (vollständiger Hash und Bytezahl bereits im
gemeinsamen Bestand). Maximal 1000 Dateien je Vorschau; die Duplikatsuche ist
auf 10.000 Indexeinträge begrenzt. Zusätzlich liest der Bestandsabgleich
höchstens 4 MiB JSON-Metadaten je Dokument und 64 MiB je Vorschau (einschließlich
privater Einträge). Bei Überschreitung werden auch bereits gesammelte Treffer
verworfen; der Bestandsstatus ist unbekannt, die Duplikatprüfung innerhalb der
Auswahl und der normale Import bleiben möglich. Metadaten werden weder gekürzt
noch gelöscht. Ein fehlender, inkonsistenter oder nicht
lesbarer Index meldet wie ein überschrittenes Limit „unbekannt“. Die Vorschau
öffnet den vorhandenen SQLite-Index ausschließlich lesend; Initialisierung,
Reparatur und Wiederherstellung bleiben dem normalen Speicherbetrieb vorbehalten.
Private Mail- und Chatdokumente zählen nicht zum gemeinsamen Duplikatabgleich.
SQLite kann dabei betriebsübliche WAL-/Shared-Memory-Leseverwaltung ausführen;
Dokumente, Herkunftsmetadaten und Audit werden durch den Abgleich nicht verändert. Optional lassen sich Tags (maximal 10, je 40 Zeichen) und ein Status
für genau diesen Import mitgeben; gespeicherte Standardeinstellungen bleiben
unverändert. Die Bestätigung nutzt den normalen Importablauf erneut — die
Vorschau legt keine Zwischendaten auf dem Server ab.

Innerhalb der Auswahl erkennt die Vorschau zusätzlich wiederholte Inhalte
anhand des vollständigen SHA-256 und der Bytezahl. Nur weitere Vorkommen
nach der ersten Datei erhalten `duplicate_in_batch: true`; die Anzeige und
Summen unterscheiden dies von bereits im gemeinsamen Bestand gefundenen
Inhalten (`duplicate`). Der Stapelabgleich funktioniert auch ohne lesbaren
Bestandsindex. Dateiname und gekürzte Anzeige-Hashes sind keine Identität.
Diese Vorschau überspringt keine Dateien und ändert weder Speichern noch
physische Deduplizierung.

Der Bestandsabgleich verbindet die vorhandenen SQLite-Projektionen
`document_listing` und `scan_file` über Dokument-ID und relativen Pfad.
Nur bei übereinstimmendem Metadatenpfad, vollständigem SHA-256 und einer
gültigen indizierten Bytezahl ist ein Treffer möglich. Eine vorhandene
Metadaten-Größe muss ebenfalls übereinstimmen. Fehlende oder widersprüchliche
öffentliche Einträge ergeben einen unbekannten Bestandsstatus; private
Dokumente bleiben ausgeschlossen. Auch eine nicht eindeutig lesbare
Sichtbarkeitskennzeichnung wird nicht als gemeinsamer Bestand interpretiert;
der Bestandsstatus bleibt dann unbekannt. Historische Dokumente ohne
Attributfeld und explizit gemeinsam freigegebene Chat-Anhänge bleiben
vergleichbar. Der Treffer beschreibt den Indexstand,
keine erneute Verifikation der gespeicherten Datei und keine physische
Deduplizierung.

Kann eine temporäre Uploaddatei während der Vorschau nicht gelesen oder
zurückgespult werden, wird die gesamte Vorschau mit HTTP 503 und der
Position der betroffenen Datei abgebrochen. Es gibt keine Teilvorschau
oder Erfolgsbestätigung; die Auswahl kann erneut versucht werden. Die
Diagnose protokolliert nur den Ausnahmetyp, keine Dateiinhalte oder
Ausnahmetexte. Der Größenlimit-Fehler bleibt HTTP 400. Es werden weder
Dokumente gespeichert noch Herkunftsdaten geändert.

The browser checks that each selected file fits into an otherwise empty upload
batch before creating a checkpoint or sending any request, unless the current
browser-folder staging capability permits a large-file transfer. This uses the
same conservative multipart estimate as batch construction (including UTF-8
path bytes). Known oversized unsupported files are rejected before a partial
import. Supported large files use the staged path below. The server remains
authoritative for actual request limits and partial failures.

Zusätzlich begrenzt ein kooperatives Zeitbudget von drei Sekunden den
lesenden Bestandsabgleich: SQLite prüft die Frist während der Abfrage, und
die Anwendung prüft sie zwischen Metadatensätzen sowie vor der Rückgabe.
Bei Ablauf sind alle Bestandstreffer unbekannt. Die Prüfung innerhalb der
Auswahl und der Import bleiben davon unabhängig. Die Frist ist kein
garantierter HTTP-Timeout: blockierende Dateisystemoperationen, SQLite-
Sperrwartezeiten und einzelne JSON-Parseraufrufe können sie überschreiten.

Resumable folder-batch metadata snapshots now accept at most 1 MiB of UTF-8
JSON, on both first persistence and subsequent reads. Duplicate keys, non-integer
schema versions, invalid UTF-8 strings and excessive JSON nesting are rejected
rather than silently choosing a value. The existing retryable HTTP 503 path
is used before any document or inbox write. Invalid existing control files are
preserved for diagnosis; an administrator must inspect them before retrying.
The limit also applies to unusually large configured default tags or states.
Valid Unicode metadata, actor isolation and the first-batch snapshot remain
unchanged. This is not a transaction spanning the document store and upload.

## Große Dateien im Browser-Ordnerimport / Large files in browser folder imports

**DE:** Unter Dokumente → Ordner importieren bleibt die Ordnerstruktur samt
Herkunft und gespeicherten Tags/Status des ersten Teilpakets erhalten. Kleine
Dateien laufen wie bisher in begrenzten Multipart-Paketen; eine große Datei
wird, wenn die aktuelle V1-Laufzeit dies anbietet, in bestätigten Teilstücken
von höchstens 8 MiB übertragen. Die Wahl der Übertragung berücksichtigt auch
den geschätzten Multipart-Overhead. Bei einem Verbindungsabbruch bleibt der
bestätigte Dateizähler unverändert, bis der Server das Original geprüft und
bestätigt hat. Mit derselben Auswahl und demselben Browser-Sitzungskontext
über **Vollständig importieren** fortsetzen; bereits bestätigte Dateien werden
nicht neu angelegt. Eine neue Anmeldung oder geänderte Auswahl ist keine
Garantie für eine Wiederaufnahme. ZIP-Dateien werden als unveränderte Originale
importiert und dabei nicht entpackt. Es gibt keine automatische Buchung,
keinen Datei- oder Ordnerumbau und keinen Upload im Hintergrund.

**Admin:** Unter Einstellungen → Dokumente & Medien gelten 1–4096 MiB je
Anfrage bzw. fortsetzbarer Datei. Der Wert 0 entfernt die feste
Gesamtdateigrenze für die unterstützten V1-Browser-Ordnerdateien; kleine
Multipart-Pakete behalten ihre Transportgrenze. Privater Speicher,
Dateisystemkompatibilität, freie Kapazität, Berechtigungen, Quarantäne und
bestehende Pfad-/Archivgrenzen gelten weiter. Die Laufzeitübersicht meldet
Browser-Ordner und Einzeldateien getrennt für den aktuellen Benutzer und
Speicherzustand. Die Prüfung ist eine Verfügbarkeitsangabe, keine Zusage für
einen beliebig großen Upload. Die Browser-Freigabe aktiviert native Android-SAF-Ordner nicht automatisch:
Dafür muss die installierte App die fortsetzbare SAF-Bridge unterstützen und
der aktuelle Server ausdrücklich die V1-Zwischenablage auf demselben
Datenträger anbieten. Ohne Fähigkeitssignal gelten die bisherigen
Anfragegrenzen; eine positive Gesamtdateigrenze bleibt verbindlich. Im
nativen Bridge-Vertrag bedeutet -1 nicht verfügbar, 0 keine feste
Gesamtdateigrenze und eine positive Zahl die maximale Datei in Bytes.
Shadow/V2, feste Archiv-/Akten-Imports und andere Protokolle werden hier
nicht freigegeben.
Keine Änderung an der vorhandenen Einzeldatei-Funktion.

**EN:** Documents → Import folder preserves subfolders, source provenance and
the tags/status saved by the first batch. Small files keep bounded multipart
requests; an oversized file uses confirmed chunks of at most 8 MiB when the
current V1 browser-folder capability is available. The decision includes the
estimated multipart overhead. If the connection drops, the confirmed file
count advances only after the server verifies and acknowledges the original.
Use **Import completely** with the same selection and browser-session context
to resume; previously acknowledged files are not created again. Reloading a
new session or altering the selection is not a guaranteed resume. ZIP files
remain opaque originals; this import does not extract them. No automatic
bookings, source modification or background upload is introduced.

**Admin:** Under Settings → Documents & media, 1–4096 MiB limits each request
or resumable file. Setting 0 removes the fixed total-file limit for supported
V1 browser-folder files; small multipart requests retain their transport cap.
Private staging, filesystem compatibility, free space, authorization,
quarantine and existing path/archive safeguards still apply. The inventory
reports current browser-folder capability separately from ordinary single-file
import; availability is not a guarantee of any arbitrary file size. Browser support does not automatically enable native Android SAF folders:
the installed app must provide the resumable SAF bridge and the current server
must explicitly advertise same-device V1 staging. Without this capability,
existing request limits apply; a positive total-file cap remains binding.
In the native bridge contract, -1 means unavailable, 0 means no fixed
total-file cap, and a positive number is the maximum file size in bytes.
Shadow/V2, fixed archive/case imports and other protocols are not enabled
by this change. Ordinary single-file behaviour is unchanged.

![Zweisprachig beschriftete Skizze des gemischten Ordnerimports und der Wiederaufnahme — mixed-folder resume design sketch](screenshots/folder-staged-import.svg)

Skizze mit synthetischen Beispielen, kein Screenshot. / Design sketch using
synthetic examples, not a screenshot. Hosted Chromium acceptance exercises
German at 390 px and English at 1280 px, keyboard submit/resume, a deliberately
lost chunk acknowledgement and exact final provenance. Native-device testing
remains separate. The native bridge acceptance is not evidence that a
particular installed app, device or server has enabled staged SAF folders.

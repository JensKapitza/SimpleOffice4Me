# Persönlicher Bücherkatalog / Own book catalog

Bibliothek → Eigene Bücher (JSON) downloads a version 3 catalog of books
owned by the signed-in administrator. This export cannot be used to export
another account's collection, even by an administrator.

Format: `simpleoffice.library.owned-catalog`, version `3`. Every entry in
`books` has a source ID, title, known bibliographic metadata and any existing
work, edition and copy IDs. The source ID is unique within the export; ISBN
identifies an edition, not an individual copy. A permitted shelf path is
included when available. Versions 2 and 3 include the optional book description
(the inventory description, not arbitrary private custom fields). Version 3
also preserves the inventory `page_count` field (up to 20 characters).
The current importer reads versions 1, 2 and 3; older importers reject newer
versions. Both installations must support version 3 for this round trip.
Shelf text is not an instruction to assign an object
in another installation.

The export does not include attachments, private reading information, loan
records or borrower data, internal notes, or device identifiers. It does not
write to the catalog. This is a catalog download, not a complete backup or
a restore function. CSV, RIS, BibTeX and Calibre exports are unchanged.

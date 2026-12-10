# Persönlicher Bücherkatalog / Own book catalog

Bibliothek → Eigene Bücher (JSON) downloads a version 2 catalog of books
owned by the signed-in administrator. This export cannot be used to export
another account's collection, even by an administrator.

Format: `simpleoffice.library.owned-catalog`, version `2`. Every entry in
`books` has a source ID, title, known bibliographic metadata and any existing
work, edition and copy IDs. The source ID is unique within the export; ISBN
identifies an edition, not an individual copy. A permitted shelf path is
included when available. Version 2 also includes the optional book description
(the inventory description, not arbitrary private custom fields). The current
importer reads versions 1 and 2; older version-1-only importers reject version 2.
Shelf text is not an instruction to assign an object
in another installation.

The export does not include attachments, private reading information, loan
records or borrower data, internal notes, or device identifiers. It does not
write to the catalog. This is a catalog download, not a complete backup or
a restore function. CSV, RIS, BibTeX and Calibre exports are unchanged.

# Bücher-JSON-Prüfung / Book catalog JSON preview

- Vorher: Bibliothek → CSV importieren; Bücher-JSON nur herunterladen.
- Nachher (Vorschau): Bibliothek → Bücher-JSON prüfen → Datei wählen
  → Datei prüfen → Ergebnis (neue Exemplare, Wiederholungen, Konflikte).
- Beispiel: zwei identische ISBNs, Titel „Atlas example“, Hinweise „Regal A“
  und „Regal B“. Regale aus der Datei sind beschreibender Text, keine Zuweisung.
- Die Prüfung selbst ändert nichts am Bestand. Lesen, Ausleihe, Anhänge und
  vollständige Sicherung/Wiederherstellung sind nicht Teil dieses Schritts.

Existing CSV workflows are unchanged. The JSON checker is administrator-only
and does not save the selected file. Reuse the same source name if checking the
same collection again. Example rows are capped by the existing import planner;
the summary counts all validated rows. Matching an original object ID shows a book as already in the current user's own catalog. The same file in a different account does not inspect or reveal the source owner's objects. A full backup restore is not available.

## Sketch
```text
Before: [CSV importieren]                          [Eigene Bücher (JSON) ↓]
After:  [CSV importieren] [Bücher-JSON prüfen]    [Eigene Bücher (JSON) ↓]
         ▼
         Datei wählen · Name für diese Quelle · [Datei prüfen]
         Ergebnis: Bereits im eigenen Bestand: 2
           Atlas example (9783161484100) · Regalname aus Datei: Regal A
           Atlas example (9783161484100) · Regalname aus Datei: Regal B
```

Nach erfolgreicher Vorschau können neue, konfliktfreie Exemplare separat bestätigt
werden. Zur Bestätigung wählt man dieselbe Datei erneut aus. Die
Bestätigung ist an Datei, Quelle, Sitzung und die konkret vorgemerkten Exemplare gebunden. Ändert sich die Auswahl, wird eine neue Vorschau verlangt. Vorhandene Exemplare bleiben
unverändert, auch bei erneutem Bestätigen. Der Import macht keine Regalfreigaben.
This is an additive catalog import, not a backup restore.

CSV and owned-catalog JSON use independent UUID namespaces for copy, work and
edition identifiers, even if a CSV source name exactly matches the internal JSON
source label. Existing CSV IDs and replay semantics are unchanged.

Version 2 preserves the optional inventory book description through the existing
CSV validation and storage path (up to 4,000 characters, with line breaks).
Version 1 remains importable. Source IDs and UUID namespaces are unchanged;
reimporting an unchanged version 1 record without a description does not create
a second copy. A newly supplied description on an already imported record is a
changed-source conflict, never an automatic overwrite.

Version 3 adds the optional inventory `page_count` metadata field. It is a
single-line string limited to 20 characters, consistent with the inventory
form, not a conversion of legacy bibliographic `pages` ranges. Versions 1
and 2 remain strict and importable; no copy ID or fingerprint changes when
the field is absent. Adding a count to an already imported source record is
a changed-source conflict. CSV column mapping and both previews expose the
page count as well. Existing CSV exports are unchanged.

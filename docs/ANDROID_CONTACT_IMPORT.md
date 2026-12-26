# Kontakte aus Android importieren

In der installierten Android-APK unter **Gerätequellen → Aus Android-Kontakten importieren**:

1. Erlaube lesenden Zugriff auf die Android-Kontakte.
2. Wähle genau ein Android-Konto. Die von SimpleOffice nach Android exportierten Kontakte stehen nicht als Quelle zur Wahl.
3. Prüfe die Namen und die Anzahl neuer, verknüpfter und übersprungener Kontakte. Bei mehreren Seiten wähle **Importoptionen → Neue Kontakte in diesem Fenster übernehmen**, um weitere Seiten des gewählten Kontos ohne zusätzliche Einzelbestätigung zu verarbeiten. Alternativ kannst du die aktuelle Seite einzeln übernehmen, sie bewusst überspringen oder zur nächsten Seite wechseln, wenn keine neuen Kontakte angezeigt werden. Bei einer einzigen Seite bleibt **Neue Kontakte übernehmen** verfügbar.

Der Stapelmodus zeigt übernommene, bereits verknüpfte und übersprungene Kontakte sowie Geburtstagskonflikte je Fenster kumuliert an. Er verarbeitet maximal 10.000 Datensätze pro Vordergrundfenster, mit frischer serverseitiger Prüfung jeder Seite. Ist die nächste Seite möglicherweise zu groß für das Fenster, bleibt sie unverändert und die App bietet **Nächstes Fenster prüfen** an; erst eine neue Auswahl setzt den Import fort. Er ändert keine verknüpften Kontakte und schreibt nicht nach Android. Spätere Seiten werden nicht einzeln angezeigt; die Quelle ist das ausgewählte Konto, kein unveränderlicher Gesamtsnapshot. **Schließen** beendet weitere Stapel; ein bereits abgesendeter Schreibvorgang kann noch fertig werden. Bei Fehlern den Zielbestand prüfen und den Import neu starten; bereits verknüpfte IDs werden nicht erneut angelegt. Bisherige Seiten bleiben gespeichert; kein globaler Rollback und keine dauerhafte Cursor-Speicherung.

Es werden Name, Telefonnummern, E-Mail-Adressen und ein eindeutiger Geburtstag kopiert. Ein Geburtstag ohne Jahr bleibt ohne Jahr. Liefert derselbe Android-Kontakt mehrere Geburtstage, wird er auf dieser Seite als Konflikt gezählt und nicht automatisch übernommen. Fotos, Notizen, Adressen und Organisationen werden in diesem Schritt nicht importiert. Kontakte mit gleichem Namen werden nicht automatisch zusammengeführt.

### Widersprüchliche Geburtstage bei verknüpften Kontakten

Unter **Änderungen prüfen → Geburtstagskonflikt lösen** stehen das Android- und das SimpleOffice-Datum nebeneinander.
**Android-Datum übernehmen** ändert nur den Geburtstag in SimpleOffice. Für einen rein lokalen Android-Kontakt kann
alternativ **SimpleOffice-Datum übernehmen** gewählt und der Schreibzugriff separat bestätigt werden. Bis zur
Bestätigung ändert sich nichts. Leere Daten, weitere offene Feldänderungen und mehrere Geburtstagszeilen werden
nicht auf diesem Weg aufgelöst. Eine nachträgliche Änderung erfordert eine neue Vorschau.

## Verknüpfte Kontakte ändern

Der Erstimport verändert Android-Originale und verknüpfte SimpleOffice-Kontakte nicht. Im Papierkorb vorgemerkte Verknüpfungen werden nicht neu angelegt. Importierte Kontakte erzeugen beim separaten Export nach Android keine zusätzliche Kopie.

- **Android → SimpleOffice:** Wähle **Änderungen prüfen** und bestätige eindeutig nur auf Android geänderte Namen oder Geburtstage einzeln.
- **SimpleOffice → Android:** Bei einem bereits verknüpften Gerätekontakt ohne Android-Konto kannst du einen bestehenden Geburtstag ersetzen, wenn ausschließlich SimpleOffice ihn geändert hat. Prüfe beide Werte. Falls Android erst Schreibzugriff erfragt, wähle den Kontakt danach erneut aus und bestätige auf der frischen Vorschau **Auf Android übernehmen**.
- Wenn sich beide Seiten unterscheiden oder die Vorschau nicht mehr aktuell ist, wird nichts automatisch überschrieben. Nach einem nicht bestätigten Schreibvorgang zuerst den Vergleich erneut öffnen. Die Rückrichtung legt keine Einträge an, löscht nichts und schreibt nicht in fremde Android-Konten. Es gibt keinen automatischen Hintergrundabgleich.

Sind nach einem abgebrochenen Abgleich beide Seiten schon gleich, kannst du den **Abgleichstand bestätigen**. Das setzt nur die Grundlage für künftige Vergleiche. Kontakt- oder Terminwerte werden dabei nicht geändert.

## Prüfung

- `python -m unittest tests.test_android_sync_preview_http tests.test_contact_store tests.test_contact_recovery_http`
- Android-Unit-Test `AndroidContactImportRecordTest` und Wegwerfemulator-Lauf `tools/run_android_contacts_provider_acceptance.sh`. Der native Test prüft synthetische Android-Daten mit mehreren Telefonnummern, mehreren E-Mails, Geburtstagskonflikt und getrennten IDs für gleichnamige Einträge.

## Entwicklungsschritte des Erstimports

Die Nachweise in dieser Tabelle beziehen sich auf die damaligen Zwischenstände.

| Datum / Bereich | Änderung | Prüfung |
| --- | --- | --- |
| 2026-12-03 · Android / Kontakt-Erstimport | **DE:** Einzelnes Android-Konto auswählen, prüfen und neue Kontakte mit mehreren Telefonnummern, E-Mails und ggf. jahrlosem Geburtstag lokal übernehmen. Konflikte nicht automatisch auflösen; CalDAV-Veröffentlichung der Terminimporte bleibt erhalten. **EN:** Select one Android contact account, review and import new entries with multiple phones, emails and optional yearless birthday. Do not silently resolve conflicts; preserve CalDAV publication for imported appointments. | **DE:** Host-Java-, HTTP- und Runner-Prüfungen lokal grün; natives Contacts-Provider-Instrumentarium kompiliert. APK- und Geräteabnahme bleiben ausstehend. **EN:** Local host Java, HTTP and runner checks passed and native Contacts instrumentation compiles. APK and device acceptance remain pending. |

### Nachträglich hinzugekommene Nummern und E-Mail-Adressen

Bei einem bereits verknüpften Kontakt unter **Gerätequellen → Vergleichen → Änderungen prüfen**
können neue Nummern und E-Mail-Adressen vom gewählten Android-Konto nach
SimpleOffice übernommen werden. Dazu einen einzelnen Kontakt auswählen und
die Vorschau bestätigen. Vorhandene Hauptwerte, vCard-Kennzeichnungen und
Gruppen bleiben bestehen. Fehlt im Android-Snapshot ein bisheriger Wert oder
wurde er ersetzt, zeigt der Vergleich einen Konflikt; auch gleichzeitig
angezeigte Änderungen werden nicht übernommen. Ein geänderter Kontaktstand
macht die alte Freigabe ungültig. Diese Ergänzung schreibt nicht nach Android.

### Telefonnummern und E-Mail-Adressen auf Android ergänzen

Unter **Gerätequellen → Kontakte → Änderungen prüfen → SimpleOffice → Android**
zeigt die App zuerst die neue Nummer und/oder Adresse des verknüpften lokalen
Gerätekontakts. Pro Bestätigung kann je Feld höchstens ein Wert ergänzt werden.
Android-Schreibzugriff und die Bestätigung sind getrennt. Bestehende Werte,
Bezeichnungen und Kontakte anderer Konten werden nicht überschrieben. Nach dem
Speichern liest die App denselben Datensatz zurück; erst wenn er genau mit der
Vorschau übereinstimmt, wird der gemeinsame Abgleichstand aktualisiert. Ist die
Bestätigung unterbrochen worden, zuerst neu vergleichen statt blind wiederholen.

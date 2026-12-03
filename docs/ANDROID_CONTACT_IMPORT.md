# Kontakte aus Android importieren

In der installierten Android-APK unter **Gerätequellen → Aus Android-Kontakten importieren**:

1. Erlaube lesenden Zugriff auf die Android-Kontakte.
2. Wähle genau ein Android-Konto. Die von SimpleOffice nach Android exportierten Kontakte stehen nicht als Quelle zur Wahl.
3. Prüfe die Namen und die Anzahl neuer, verknüpfter und übersprungener Kontakte. Übernimm neue Kontakte bewusst mit **Neue Kontakte übernehmen**. Fahre bei Bedarf mit der nächsten Seite fort.

Es werden Name, Telefonnummern, E-Mail-Adressen und ein eindeutiger Geburtstag kopiert. Ein Geburtstag ohne Jahr bleibt ohne Jahr. Liefert derselbe Android-Kontakt mehrere Geburtstage, wird er auf dieser Seite als Konflikt gezählt und nicht automatisch übernommen. Fotos, Notizen und Adressen werden in diesem Schritt nicht importiert. Kontakte mit gleichem Namen werden nicht automatisch zusammengeführt.

Der Import verändert Android-Originale nicht. Bereits verknüpfte SimpleOffice-Kontakte werden nicht überschrieben; noch im Papierkorb vorgemerkte Verknüpfungen werden nicht neu angelegt. Importierte Kontakte erzeugen beim Export auf Android keine zusätzliche Kopie. Bestehende Änderungen auf beiden Seiten werden durch diesen Erstimport noch nicht abgeglichen. Der Import bleibt lokal in der APK.

## Prüfung

- `python -m unittest tests.test_android_sync_preview_http tests.test_contact_store tests.test_contact_recovery_http`
- Android-Unit-Test `AndroidContactImportRecordTest` und Wegwerfemulator-Lauf `tools/run_android_contacts_provider_acceptance.sh`. Der native Test prüft synthetische Android-Daten mit mehreren Telefonnummern, mehreren E-Mails, Geburtstagskonflikt und getrennten IDs für gleichnamige Einträge.

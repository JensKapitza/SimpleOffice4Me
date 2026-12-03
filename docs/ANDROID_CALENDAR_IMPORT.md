# Termine aus Android importieren

In der installierten Android-APK unter **Gerätequellen → Aus Android-Kalender importieren**:

1. Erlaube der App bei Bedarf den lesenden Zugriff auf den Gerätekalender.
2. Wähle einen sichtbaren Android-Kalender, einen eigenen SimpleOffice-Kalender und den Zeitraum (UTC). Das SimpleOffice-Konto wird nicht als Android-Quelle angeboten.
3. Prüfe die Vorschau. Sie zeigt bis zu 25 übernehmbare Einträge pro Seite, wie viele bereits verknüpft sind und wie viele übersprungen wurden.
4. Wähle **Neue Termine übernehmen**. Wenn weitere Einträge vorliegen, gehe danach zur nächsten Seite. Unveränderte Seiten ohne neue Termine lassen sich ebenfalls weiterblättern.

Importiert werden private Einzeltermine mit Titel, Start, Ende, Zeitzone und optionalem Ort. Serien, Serienausnahmen, abgesagte oder nicht eindeutig darstellbare Einträge werden übersprungen. Notizen, Erinnerungen und Einladungen werden nicht übertragen. Der Zeitraum grenzt nach Terminbeginn ein; ein früher begonnener Termin fällt daher nicht allein wegen seines Enddatums hinein.

Dies ist **kein bidirektionaler Abgleich**. Verknüpfte SimpleOffice-Termine werden nicht überschrieben; Originale und Löschungen in Android bleiben unberührt. Importierte Termine werden vorerst nicht erneut über den separaten SimpleOffice-Export nach Android kopiert. Ein App-Neustart erhält die lokale Gerätekennung; auf ein anderes Gerät wird diese Kennung nicht übertragen.

Neue Termine werden im normalen CalDAV-Sync-Journal erfasst. Bereits verbundene CalDAV-Clients sehen die neuen Termine beim nächsten Sync; nach einem vorübergehenden Schreibfehler wird der Journaleintrag beim nächsten Sync nachgetragen.

Beim Verlassen der Seite wird eine offene Vorschau verworfen. Ein bereits gesendeter Import kann noch fertig werden. Wenn der Import nicht bestätigt wurde, prüfe zuerst den Zielkalender und öffne dann eine neue Vorschau. Der Server bindet die Vorschau an Sitzung, Quell- und Zielwahl sowie die geprüften Zeilen. Beim Import prüft die APK die Android-Daten erneut und der Server schreibt nur neue Einträge. Vorschau und Import laufen lokal innerhalb der APK.

## Prüfung

- `python -m unittest tests.test_android_sync_preview_http tests.test_android_managed_snapshot`
- Android-Java-Tests: `AndroidCalendarImportProviderTest`, `AndroidCalendarImportRecordTest` und `AndroidDeviceSourcePreviewTest`.
- `AndroidCalendarImportClientAcceptance` verwendet im Wegwerfemulator die echte Android-JSON-Implementierung, nicht die Stub-Klassen des Gradle-Unit-Tests.
- Die echte Android-Kalenderquelle und der native Dialog sind noch im Wegwerfemulator zu prüfen.

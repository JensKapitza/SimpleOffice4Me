# Termine aus Android importieren

In der installierten Android-APK unter **Gerätequellen → Aus Android-Kalender importieren**:

1. Erlaube der App bei Bedarf den lesenden Zugriff auf den Gerätekalender.
2. Wähle einen sichtbaren Android-Kalender, einen eigenen SimpleOffice-Kalender und den Zeitraum (UTC). Das SimpleOffice-Konto wird nicht als Android-Quelle angeboten.
3. Prüfe die Vorschau. Sie zeigt bis zu 25 übernehmbare Einträge pro Seite, wie viele bereits verknüpft sind und wie viele übersprungen wurden.
4. Wähle **Neue Termine übernehmen**. Wenn weitere Einträge vorliegen, gehe danach zur nächsten Seite. Unveränderte Seiten ohne neue Termine lassen sich ebenfalls weiterblättern.

Wenn du denselben Kalender bereits [direkt aus Google in SimpleOffice importierst](GOOGLE_KALENDER_SYNC.md),
verwende nur einen der beiden Wege. Android und der direkte Google-Import erkennen ihre jeweils eigenen
Einträge; derselbe Termin kann bei doppeltem Import zweimal erscheinen. Der direkte Google-Import
schreibt keine Änderungen zu Google zurück. Der bestätigte Rückweg unten gilt für unterstützte
Einzeltermine in einem eigenen lokalen Android-Kalender.

Importiert werden private Einzeltermine mit Titel, Start, Ende, Zeitzone und optionalem Ort. Abgesagte, nicht unterstützte oder nicht eindeutig darstellbare Einträge werden übersprungen. Notizen, Erinnerungen und Einladungen werden nicht übertragen. Der Zeitraum grenzt nach Terminbeginn ein; ein früher begonnener Termin fällt daher nicht allein wegen seines Enddatums hinein.

### Einfache Serien aus dem lokalen Android-Kalender

Neue endliche tägliche und wöchentliche UTC-Serien (einschließlich Ganztag) werden bei Auswahl des
Kalenders als **ein** Serientermin übernommen. Die Vorschau zeigt die Anzahl der Termine und Auslassungen.
Die Ersteinstellung sucht nach dem Start der Serie; das gewählte Zeitfenster kürzt die Serie nicht.
Unterstützt: zwei bis 52 vorgesehene Vorkommen, Abstand ein bis vier Tage bzw. Wochen, eindeutige Auslassungen.
Serien mit verschobenen Einzeltagen, anderen zusätzlichen Regeln oder Zeitzonen, Serientermine aus
Cloud-Kalendern und Änderungen an bereits verknüpften Serien werden nicht automatisch übernommen.

## Verknüpfte Einzeltermine ändern

Der Erstimport überschreibt keine vorhandenen Termine. Bei einer eindeutig nur auf Android vorgenommenen Änderung kannst du unter **Änderungen prüfen** den verknüpften Einzeltermin auswählen und die angezeigten Werte **In SimpleOffice übernehmen**. Unterschiede und Konflikte werden mit ihrer Quelle angezeigt. Sind beide Seiten verändert, wird nichts automatisch übernommen. Bestehende Einladungen, Erinnerungen, Serien und extern bearbeitete CalDAV-Dateien benötigen weiterhin den jeweiligen Editor.

Android-Originale und Löschungen bleiben unberührt. Importierte Termine werden nicht erneut über den separaten SimpleOffice-Export nach Android kopiert. Ein Neustart erhält die lokale Gerätekennung; ein anderes Gerät hat eine andere Kennung. Für einen eigenen lokalen Android-Kalender bietet **Änderungen prüfen → SimpleOffice → Android** die Rückrichtung für Titel, Ort oder Beginn und Ende eines verknüpften Einzeltermins an. Prüfe alte und neue Werte und bestätige **Auf Android übernehmen**. Falls Android erst Schreibzugriff erfragt, wähle den Termin danach erneut aus. Die Rückrichtung wechselt weder Zeitzone noch die Art des Termins (ganztägig oder mit Uhrzeit). Serien, Kalender mit Fremdkonto oder Termine mit Einladungen und Erinnerungen bleiben unverändert.

Neue Termine und bestätigte Änderungen erscheinen im normalen CalDAV-Sync-Journal. Ganztägige Anfangs- und Enddaten bleiben Datumseinträge ohne Zeitzonenverschiebung. Nach einem vorübergehenden Schreibfehler wird der Journaleintrag beim nächsten Sync nachgetragen.

Beim Verlassen der Seite wird eine offene Vorschau verworfen. Ein bereits gesendeter Import kann noch fertig werden. Wenn der Import nicht bestätigt wurde, prüfe zuerst den Zielkalender und öffne dann eine neue Vorschau. Der Server bindet die Vorschau an Sitzung, Quell- und Zielwahl sowie die geprüften Zeilen. Beim Import prüft die APK die Android-Daten erneut und der Server schreibt nur neue Einträge. Vorschau und Import laufen lokal innerhalb der APK.

Sind nach einem abgebrochenen Abgleich beide Seiten schon gleich, kannst du den **Abgleichstand bestätigen**. Das setzt nur die Grundlage für künftige Vergleiche. Kontakt- oder Terminwerte werden dabei nicht geändert.

## Prüfung

- `python -m unittest tests.test_android_sync_preview_http tests.test_android_managed_snapshot`
- Android-Java-Tests: `AndroidCalendarImportProviderTest`, `AndroidCalendarImportRecordTest` und `AndroidDeviceSourcePreviewTest`.
- `AndroidCalendarImportClientAcceptance` verwendet im Wegwerfemulator die echte Android-JSON-Implementierung, nicht die Stub-Klassen des Gradle-Unit-Tests.
- Erstimport und Quellenauswahl wurden mit dem Android-Provider im Wegwerfemulator geprüft. Für die neueren Änderungen sind die zugehörigen Prüfungen am exakten PR-Stand maßgeblich; ein physisches Gerät und der vollständige Dialog-Klickpfad wurden nicht abgenommen.

## Entwicklungsschritte des Erstimports

Die Nachweise in dieser Tabelle beziehen sich auf die damaligen Zwischenstände.

| Datum / Bereich | Änderung | Prüfung |
| --- | --- | --- |
| 2026-12-03 · Android / Kalender-Erstimport | **DE:** Einzeltermine aus ausgewähltem Android-Kalender nach lokaler Vorschau und Bestätigung in einen eigenen Kalender kopieren, ohne stilles Überschreiben oder doppelten Android-Export. **EN:** Copy selected single Android events into an owned calendar after local preview and explicit approval, without silent replacement or duplicate Android export. | **DE:** 13 Java-Tests und 32 von 33 HTTP-/Bestandstests grün, ein optionaler Test übersprungen. Java→Flask-Loopback an synthetischen Terminen geprüft; nativer Dialog im Emulator und bidirektionaler Abgleich offen. **EN:** 13 Java cases and 32 of 33 HTTP/regression cases passed, one optional case skipped. Java-to-Flask loopback verified with synthetic events; native emulator interaction and two-way reconciliation remain open. |
| 2026-12-03 · Android / Kalenderimport am Systemprovider prüfen | **DE:** Wegwerfemulator prüft sichtbare Gerätequelle, ausgeschlossene SimpleOffice-Kalender, Datum über die Sommerzeitgrenze, 25er-Seiten, Serienfilter und Abbruch. **EN:** Disposable emulator acceptance covers source isolation, all-day DST boundaries, 25-row pagination, excluding series, and cancellation. | **DE:** Instrumentierung gegen Android-API kompiliert; acht lokale Build-/Runner-Tests bestanden. Der neue AVD-Lauf und eine Abnahme des Klickpfads stehen aus. **EN:** Android instrumentation compiles and eight build/runner tests pass locally. The new AVD run and the native UI click path remain unverified. |
| 2026-12-03 · Android / Kalender-JSON im echten Android-Lauf prüfen | **DE:** Vier Protokollfälle aus dem Gradle-JVM-Test mit Android-Stubs in die verpflichtende AVD-Instrumentierung verschoben. Der Host-Build verwendet keine Fake-JSON-Klassen und kein globales Mocking. **EN:** Move four protocol cases from the JVM’s Android stubs to mandatory AVD instrumentation without replacing JSON or relaxing the checks. | **DE:** Protokollprobe mit Android-JSON und acht Runner-/Build-Tests lokal grün; GitHub-Emulator erneut ausstehend. **EN:** Android JSON protocol probe and eight runner/build cases passed locally; new hosted AVD result pending. |
| 2026-12-03 · Android / Kalenderimport in CalDAV veröffentlichen | **DE:** Frisch importierte Kalendertermine werden transaktionssicher vorgemerkt und in das normale CalDAV-Journal übernommen. Ein erneuter Versuch nach einem Teilausfall bucht keine zweite Änderung. **EN:** Persist imported events with a durable handoff to the ordinary CalDAV journal; retries after a partial disk failure cannot duplicate revisions. | **DE:** 39 HTTP-/CalDAV-Tests bestanden. Ein vorhandener DAV-Token erhält zwei neue Ressourcen, Wiederholung bleibt leer. Synthetische Fehler bei Journal- und Bereinigungsschreibvorgang sind abgedeckt. **EN:** 39 HTTP/CalDAV cases passed. A prior token receives both new resources; repeat remains empty. Journal and cleanup write failures are covered. |

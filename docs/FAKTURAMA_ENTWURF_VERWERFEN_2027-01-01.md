# Fakturama-Abgleich: Gespeicherten Rechnungsentwurf verwerfen
Stand: 01.01.2027, Entwicklungszweig auf Basis von PR #1979.

## Bedienung
1. Finance → Rechnungen öffnen, gespeicherten **Entwurf** auswählen.
2. **Entwurf verwerfen** öffnen. Vorschau-Nummer, Kunde, Betrag und Folgen prüfen.
3. **Entwurf behalten** kehrt unverändert zurück. **Entwurf verwerfen** bestätigt die Archivierung.
4. Über **Verworfene Entwürfe** in der Rechnungsübersicht sind ursprüngliche Daten, Positionen, Summen, Zeitpunkt und Akteur schreibgeschützt einsehbar.
5. Die frei gewordene Work-Quelle erneut im Projekt-Rechnungsauswahlfeld oder, bei einer zugeordneten Einzelbuchung, im Vertragszeitkonto auswählen.

Keine echte Rechnung wird erstellt, gelöscht, storniert oder versendet. Es gibt keine Wiederherstellung des alten Entwurfs. Vorher manuell geteilte Vorschau-PDFs können nicht zurückgerufen werden. Eine bestehende Work-Gruppe bleibt erhalten: Ihr Rechnungsanspruch wird freigegeben, nicht die Gruppierung ihrer einzelnen Zeiten. Bestehende Ansprüche anderer Rechnungen oder Zeitkonten bleiben bestehen.

## Technische Grenzen und Integrität
- Die Bestätigung bindet den vollständigen Entwurfsstand über einen SHA-256-Fingerabdruck; auch gleichzeitige Änderungen bei identischem Zeitstempel werden erkannt. Kontaktverwaltung und Revisionsstand werden unter Rechnungs- und Projektabrechnungssperre erneut geprüft.
- Nur gewöhnliche Entwürfe mit nicht bindender DRAFT-Nummer ohne Finalisierungs-, Zahlungs-, Ausgabe- oder Vorgängerbeleg-Nachweis sind zulässig. Zweifelhafte Records werden nicht freigegeben.
- Ein atomarer Ersatz des kanonischen JSON durch einen klar typisierten Archivumschlag behält den ursprünglichen Record und Verwerfungsbeleg vollständig. Der Umschlag hat absichtlich keine aktive invoice_id auf oberster Ebene und ist dadurch für bestehende Rechnungs-, PDF- und Finanzpfade keine Rechnung. Es wird keine Rechnungsnummer verbraucht. Beschädigte Archivnachweise blockieren die strikte Work-Quellenprüfung statt versehentlich als freigegeben zu gelten.
- Finance 3.0 verwendet den separaten terminalen Status `discarded`. Manuelle pre-issue Statuswechsel über die optionale Lifecycle-Oberfläche sind gesperrt; der kanonische Rechnungsworkflow entscheidet. Ein späterer Synchronisationsversuch kann das Archiv nicht in einen aktiven Entwurf zurückwandeln. Ein bestehender Vorgänger, Finalisierungsversuch oder Ausgabenachweis sperrt den Vorgang.
- Die SQLite-Projektion und zentrale Audit-Historie sind sekundär, nicht Teil derselben JSON-Transaktion. Bei einem Fehler bleibt das kanonische Archiv maßgeblich; die Oberfläche meldet die nötige Nachprüfung. Die ursprüngliche JSON und der Verwerfungsbeleg bleiben erhalten. Es gibt keine automatische Reparaturgarantie bei einem persistenten I/O-Fehler.
- Berechtigungen orientieren sich an der bestehenden Kontaktverwaltung. Archivseiten werden nicht öffentlich gecacht. Keine Ausgabe-/Editierfunktion für verworfene Records.
- Keine automatische Migration produktiver Fakturama-Daten. Keine Aussage über GoBD-Konformität oder E-Rechnungsvalidierung allein durch diese Funktion.

## Praktische und automatisierte Prüfungen
A/C/D: Synthetischer TEST-Bestand; 0,25 h × 40 EUR netto, 19 % → 10,00 / 1,90 / 11,90 EUR. Browser mit Chromium 158.0.8127.0 und 1024 × 576: Entwurf gespeichert, wieder geöffnet und ungespeicherte Änderung verlassen; beim Verwerfen abgebrochen, danach bestätigt; Archiveintrag und erneut verfügbare Work-Quelle sichtbar. Ein unabhängiger Browser-Smoke-Test mit aktiviertem CSRF und 390/1024/1440 Pixel Breite ohne seitlichen Seitenüberlauf bestätigte den Vertragskonto-Weg: 36:00 h → 35:45 h durch erneute Übernahme derselben 15-min-Buchung, danach nicht erneut auswählbar. Kein Versand, keine produktive Finalisierung.
HTTP-/Store-Regressionen überprüfen u. a. alte Bestätigungen, fehlenden CSRF, konkurrierende Verwerfung, Kontaktschutz, Ausgabenachweise, V3-Status, Archivintegrität, erneute Reservierung und unveränderten Nummernkreis. Eine Gruppe bleibt gruppiert und ist nach Verwerfen für einen neuen Entwurf erneut verwendbar.

## CI-Kontext (PR #1979)
Der Aufbewahrungstest `test_folder_and_tag_deadlines_are_inherited_and_explained` war nach dem Jahreswechsel rot, weil Tag-Zeitpunkt vom Scan-Datum abhing, der erwartete Fristwert aber fix 2034 war. Nur die Testfixture wurde deterministisch gemacht; Produktion und Sicherheitsprüfung bleiben unverändert.
Der Abhängigkeitsaudit meldete für Pillow 13.0.0 noch CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 mit leerer Fixversionsliste. Kein Audit-Bypass, keine Ausnahmeverlängerung, kein Merge ohne grüne Pflichtprüfungen. Diese Feststellung betrifft den tatsächlich abgerufenen #1979-CI-Lauf, nicht eine Aussage über zukünftige Fixversionen.
Fakturama E/F/G/H verbleiben soweit bisher nicht praktisch nachgewiesen offen; lokale installierte Version 3-dev und Produktivdaten wurden nicht geändert.

Verifikation: 48 gezielte Python-Tests (Entwurf/Work/V3/Aufbewahrung), danach 109 Regressionstests (überlappende Auswahl mit Business Documents, Archiv, Projektabrechnung, Pfadschutz, Entwurfsaustausch und V3) erfolgreich. Der erweiterte automatisierte Chromium-Workflow bestand (1 Test), zusätzlich unabhängiger Browser-Smoke-Test. Dateigrößen- und Funktionslängenprüfung sowie `git diff --check` bestanden. Keine vollständige lokale Gesamtsuite; Remote-CI separat.

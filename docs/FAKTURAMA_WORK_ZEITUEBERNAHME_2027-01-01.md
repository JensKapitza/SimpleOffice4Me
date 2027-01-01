# Fakturama-Abgleich: Work → Vertragszeitkonto (C/D)

Stand 01.01.2027 · Issue #1865 · Basis Vertragszeitkonto #1964, Commit `af3de4ec93254ab1265dfcecdbf04ac5a2148b60`.
Geprüft wurde die lokale Flask-Weboberfläche mit isolierter temporärer Dokumentwurzel und Benutzerdatenbank, nicht der zuvor installierte Build 3-dev.

## Ablauf und fachliche Abgrenzung

Vorher: Arbeitszeit in Work erfassen und abschließen; Zeitkonto verlangt eine manuelle Belegreferenz ohne überprüfbaren Bezug zur tatsächlichen Buchung.

Nachher: Aufgaben → TEST-Aufgabe bearbeiten → expliziten Kunden zuordnen → abschließen. Kontakt → Abrechnung und Guthaben → Vertragszeitkonto → abgeschlossene, noch nicht gebundene Work-Zeit der offenen Periode auswählen → öffentlichen Leistungstext eingeben → verbindlich übernehmen. Datum, Ist-Minuten und Herkunft stammen serverseitig aus der vorhandenen Zeiterfassung. Der Minutentakt des Zeitkontos bleibt maßgeblich; die interne Notiz wird nicht übernommen. Die Quelle bleibt unverändert. Projekt-, Aufgaben- und Buchungs-ID sind nachvollziehbar. Historische Buchungen/Stornos behalten den Bezug.

Es erfolgt keine automatische Zuordnung aufgrund des Namens, keine automatische Übernahme beim Abschluss der Aufgabe und keine automatische Rechnungs-/Geldbuchung. Nur einzelne nicht gruppierte Buchungen werden übernommen. Bereits gruppierte, reservierte, in Entwürfen oder finalen Rechnungen verwendete Buchungen sind nicht auswählbar. Kalender, gruppierte Zeiten, Fahrtpauschalen/Gutschriften und ein direkter Rechnungstransfer bleiben offen. Nach Storno bleibt die Quellenreservierung absichtlich erhalten; eine kontrollierte Umwidmung ist nicht implementiert. Unterschiedlich bezeichnete, rein manuelle Referenzen können dieselbe reale Arbeit weiterhin nicht sicher erkennen.

## Prüfprotokoll (synthetische Daten)

| Fall | Schritte/Erwartung | Tatsächlicher Nachweis | Status |
| --- | --- | --- | --- |
| C/D1 | TEST-Aufgabe ohne Kontakt, 15 Minuten, zunächst nicht auswählbar; explizit Kunden zuordnen, erneut öffnen | Chromium: Kontaktzuordnung bleibt erhalten; identische Zeitbuchungs-ID | praktisch erfolgreich |
| C/D2 | 36:00 h offen; Work-Auswahl 0:15; öffentlichen mehrzeiligen Text eingeben, mit Tab/Enter buchen | Chromium: 35:45 h Rest, Auswahl nicht mehr vorhanden; Reload erhält Text und Rest; Work-/Projektdateien bytegleich | praktisch erfolgreich |
| C/D3 | 390×844, 1024×576, 1440×900, Text und Tastatur | Chromium: Import- und Hauptbereich ohne horizontalen Überlauf; Tab-Fokus/Enter am Übernahmebutton | praktisch erfolgreich für Zeitkonto, keine Aussage zum Rechnungslayout |
| C/D4 | Herkunft, Datum, intern/öffentlich, Perioden/Takt | Store-/HTTP-Tests: strukturierter unveränderlicher Bezug, getrennte Texte, Einzelrundung; interne Notiz weder im HTML noch im Ledger | getestet |
| C/D5 | Wiederholung, parallele Buchung, Gruppe/Entwurf konkurrieren, alte/manuelle UUID, Storno | Store-/HTTP-Tests: höchstens eine Reservierung, doppelte Verwendungen abgelehnt; bestehende Protokoll-/Snapshotdateien ignoriert, verwaiste/fehlerhafte Dateien blockieren | getestet |
| C/D6 | Falscher Kunde, fehlendes Recht, CSRF, offene/ungültige Aufgabe, veraltete Auswahl, beschädigte Daten | Store-/HTTP-Tests: Ablehnung ohne unerlaubte Datenänderung; Zuordnung über Aufgabenbearbeitung serverseitig geprüft; gewöhnlicher Rechnungsentwurf ohne Projektbezug benötigt keinen Projekt-Billing-Lock | getestet |
| C/D7 | Direkte Übernahme in eine Rechnung, Preis/Steuer, Fahrtpauschale, Gutschrift, Kalender | Kein entsprechender neuer Ablauf in dieser Änderung; vorherige PRs noch offen | offen |

## Sicherheitsgrenzen und Reviews

- Drei unabhängige Perspektiven (Lead, Full-Stack, QA) haben den Ansatz und Diff analysiert. Beanstandungen betrafen Invoice-Sidecars, rohe Kontaktfelder, ältere manuelle UUID-Bezüge, globale Sperrwirkung bei gewöhnlichen Entwürfen und ein defektes Ledger bei Projektansicht. Die Integration korrigierte diese Beanstandungen und ergänzte Regressionstests. Full-Stack prüfte den UI-Ablauf auch praktisch. Eine erneute unabhängige abschließende Abnahme aller Korrekturen durch Lead/QA liegt nicht vor.
- Der Client liefert nur die Auswahl/Fingerprint und den öffentlichen Text. Der Server liest die autorisierte abgeschlossene VTODO, prüft Kunden, Projekt, Datum und Minuten und speichert unter gemeinsamem Projekt-Billing-Lock mit Quell-/Ledger-Sperren. Bestehende Quellen in Rechnungen/Projektgruppen sowie historische Reservierungen werden vor der Übernahme geprüft. Bei ungültiger Persistenz wird abgebrochen, nicht stillschweigend ungültig gebucht. Zugriff über andere Protokolle ist nicht vollständig separat geprüft; der Import selbst prüft die Berechtigungen.
- Kein Anspruch auf eine vollständig transaktionale Projektverwaltung: bestehende allgemeine Projekt-Read/Modify/Write-Pfade außerhalb dieser Änderungsgrenze wurden nicht umfassend umgebaut. Kein Schutz gegen absichtliche Umgehung durch abweichende rein manuelle Referenzen.
- Keine realen Kundendaten, keine Finalisierung oder Versendung echter Rechnungen. Kein vollständiger Desktop-/Android-/CI-Sicherheitsnachweis.

## Verifikation und Integration

13 neue Store-/HTTP-Testmethoden, im gezielten Regressionslauf enthalten: **202 Tests, 197 erfolgreich, 5 übersprungen**, keine Fehler. Zusätzlich **2 Chromium-Browsertests erfolgreich** (neuer Work-Import und vorheriges Zeitkonto). Projektpolicy, Python-Dateigröße (1000 Zeilen), Funktionsgröße (300 Zeilen), Diff-Whitespace bestanden.
Die aktuelle GitHub-CI der Vorgänger #1963 und #1964 enthält fehlgeschlagene Läufe für Dependency-Audit, Scanner-Image und Ubuntu-Kompatibilität; die genauen Ursachen sind nicht abschließend geklärt. Dieser Entwurfs-PR basiert auf #1964. Vor Integration müssen die Überschneidungen mit #1963 zusammengeführt und aktuelle Pflichtprüfungen erfolgreich abgeschlossen werden. Kein Merge.

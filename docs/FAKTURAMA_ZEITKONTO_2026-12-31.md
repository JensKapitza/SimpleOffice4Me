# Fakturama-Abgleich: erster Vertragszeitkonto-Schritt (D)

Stand 31.12.2026 · Basis `8051f323f0b1e8c718dab97ea8eb4fa7c9694a6e` · Issue #1865.
Der lokale Quellcode-Test ist **kein Nachweis** für einen bereits installierten Build 3-dev.

## Bedienablauf vor/nach der Änderung

Vorher: Kontakt → Abrechnung und Guthaben zeigte Rechnungen, Geldguthaben und Empfehlungen. Es gab dort keinen getrennten Zeitanspruch mit Monatsabschluss.

Nachher: Kontakt → Abrechnung und Guthaben → **Vertragszeitkonto** → optionale erste Periode → Zeit buchen → wieder öffnen → Folgemonat eröffnen. Die neue Seite zeigt Ist-Zeit, je Leistungsbuchung aufgerundeten Verbrauch, Kontingent, Rest/Überschreitung und separate Fahrtzeit als h:mm. Längere Beschreibungen sind mehrzeilig. Historische Perioden und Buchungen sind lesbar; Storno und Neuanlage sind in der offenen Periode möglich. Ein Storno behält Original und Gegenbuchung; zur Neuanlage muss ein neuer eindeutiger manueller Bezug verwendet werden.

- Takt je Periode wählbar (1, 5, 10, 15, 30, 60 min), Voreinstellung 15 min. Fahrtzeit bleibt bewusst Ist-Zeit und mindert das Leistungskontingent nicht.
- Im direkten Folgemonat wird die alte Periode unwiderruflich geschlossen. Beim Abschluss wird Übertrag oder Verfall ausdrücklich gewählt; negative Restwerte werden **nicht** übertragen oder fakturiert. Anlegen der Folgeperiode und Abschluss erfolgen atomar.
- Manuelle Belegbezüge sind je Kontakt periodenübergreifend ohne Beachtung der Groß-/Kleinschreibung eindeutig. Kein automatischer Kalender-/Work-Bezug und keine Prüfung der externen Quelle; unterschiedliche manuelle Referenzen können dieselbe reale Arbeit bezeichnen.
- Eine Buchung enthält Datum, Ist-/Verbrauchsminuten, Beschreibung, Belegbezug, Akteur und UTC-Zeitpunkt. Kein nachträgliches Überschreiben über diese UI. Das ist eine lokale Buchungshistorie, keine rechtliche Zusicherung eines revisionssicheren Archivs.
- Rechnungen, Geldguthaben, Zahlungen und Steuerberechnung werden überhaupt nicht verändert. Kein Geldbetrag, keine Fahrpauschale, keine automatische Gutschrift. Keine echten Kundendaten, Rechnungen oder E-Mails verwendet. Das Konto ist separat von der generischen S3-Projektion ausgeschlossen.

## Prüfprotokoll

Alle Daten synthetisch und isoliert; Python 3.12, Flask-Testclient und lokal gestartete Weboberfläche mit Chromium 158, jeweils temporäre Dokumentwurzel/DB. UI- und Code-/Issue-Nachweis getrennt:

| Fall | Schritte/Erwartung | Tatsächlicher Nachweis | Status |
| --- | --- | --- | --- |
| D1 Kontingent | TEST-Kontakt, 36:00 h, 33:15 h Arbeit, Rest 2:45 h | HTTP + realer Browser: 36:00 / 33:15 / 2:45, nach Reload unverändert | praktisch erfolgreich |
| D2 Folgemonat | 2:45 in 2027-01 übertragen, 6:00 neues Kontingent → 8:45; Altperiode lesen | Browser mit expliziter Übertragwahl; Altperiode geschlossen, 2:45 historisch; einmaliger Abschluss | praktisch erfolgreich |
| D3 Fahrtzeit/Takt | 0:16 Leistung → 0:30 Verbrauch, 0:16 Fahrt separat; HTTP zusätzlich 0:30 Fahrt | Store- und HTTP-Tests: Aufwand und tatsächlicher Verbrauch getrennt; Fahrt mindert Kontingent nicht | praktisch erfolgreich in Testclient, Rundung Store-Test |
| D4 Korrektur/Verfall | Storno mit Grund; keine doppelte Umkehr; Verfall bewusst wählen; Überziehung sichtbar | Store-Tests einschl. unveränderte Altperiode, Storno, Verfall, Überziehung | Code-/Store-Nachweis; Storno/Verfall nicht im echten Browser durchgeklickt |
| D5 Alltag | lange Beschreibung, Tastatur, 1024×576 und 1440×900, Neuladen | Browser: mehrzeiliger Inhalt unverändert, Tab zum Speichern, keine horizontale Überbreite des Hauptbereichs | praktisch erfolgreich für neue Zeitkontoseite |
| D6 Sicherheit | Fremder/Leser, CSRF, Requestgröße/Typ, beschädigte Datei/Schreibfehler, konkurrierende Duplikate | 8 neue Store-/HTTP-Tests grün (403/404/413/415, unveränderte Daten bei Ablehnung; konkurrierende Belegreferenz nur einmal gebucht); S3-Inventartest grün | getestet, kein unabhängiges Review |
| D7 Geldbetrag/Fahrpauschale/Gutschrift/Work-Verknüpfung | Herkunft & Vorzeichen sowie Doppelabrechnung prüfen | Keine automatische Geldbuchung, Testclient bestätigt leere Kredit- und Rechnungsdaten. Geldleistungen, echte Quellverknüpfung und Rechnungstransfer gehören zum Folgepaket. | offen |

Weitere 98 gezielte Regressionstests (Rechnung, Kundenarchiv, Relationen, Pfadgrenzen, Work-Abrechnung, S3-Inventar, Security Controls) erfolgreich. Datei-/Funktionsgrößen und Projektpolicy erfolgreich. Kein Voll- oder installierter Desktop-Test. Die drei unabhängigen Perspektiven nach AGENTS.md waren wegen fehlender Agentenkapazität nicht verfügbar; daher nur Entwurfs-PR, keine Freigabe und kein Merge. Die bisherigen Sicherheitsgrenzen wurden separat anhand des Diffs und der beschriebenen Tests geprüft.

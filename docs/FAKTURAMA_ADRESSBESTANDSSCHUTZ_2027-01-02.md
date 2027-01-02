# Fakturama-Abgleich A/B/E – Adressbestandsschutz und Bedienbarkeit

Stand 02.01.2027, Entwicklungsstand auf PR #1982, nicht der zuvor getestete
lokale Desktop-Build 3-dev. Isolierter temporärer Bestand, synthetische
TEST-Daten. Keine produktiven Rechnungen finalisiert oder versendet.

## Ursachen

- CRM- und Kontaktadress-IDs in der Dokumentauswahl waren positionsabhängig
  (z. B. crm-0). Bei Umordnung konnte eine andere Adresse übernommen werden,
  beim Löschen konnte ein unveränderter Entwurf abgewiesen werden.
- Ein externer Entwurfspositions-/Kopfdatenabgleich löste dieselbe Adresse
  erneut auf, obwohl die Adresse nicht Teil des Austauschformats ist.
- Bei Freitext ohne Land konnte ein neuer CRM-Default das gespeicherte Land
  ändern.
- Auf schmalen Objektformularen lag die globale, schwebende Scroll-Aktion
  über dem Speichern-Button; der vorherige Browsertest benutzte Enter.

## Korrektur

Beim Wiederöffnen ist „Gespeicherte Rechnungsadresse beibehalten“
vorausgewählt. Die alte vollständige Empfängeranschrift bleibt sichtbar.
Die Adresse (einschließlich ursprünglicher Adressart/ID, Freitext und
strukturierten Werten sowie Buyer-Steuerstammdaten) kommt ausschließlich aus
dem autorisierten Entwurf; separat bearbeitete Empfängernamen und E-Adresse
bleiben editierbar. Der Austausch verwendet denselben Snapshot-Pfad.
Eine ausdrücklich ausgewählte aktuelle Adresse wird anhand ihres
kontaktgebundenen Inhaltsfingerabdrucks geprüft; bei Änderung zwischen
Auswahl und Speichern wird die Eingabe abgewiesen. Alte direkte Clients,
die für bestehende Entwürfe dieselbe gespeicherte Positions-ID senden,
behalten den Snapshot. Für neue Entwürfe bleiben rohe IDs aus alten
direkten Clients kompatibel; die Weboberfläche sendet Fingerabdrücke.
Keine Änderung an der allgemeinen Adressauswahl für Briefe.

Auf Seiten mit POST-Bearbeitungsformularen befindet sich „Nach oben
scrollen“ am Seitenende im normalen Dokumentfluss statt über dem Formular.
Auf anderen Seiten bleibt die bisherige schwebende Aktion erhalten.

## Prüfung und Ergebnis

| Fall | Vorgehen und Erwartung | Ergebnis |
| --- | --- | --- |
| A / E | 0,25 h × 40 EUR, 19 %; CRM-Adresse umsortieren, alte ID und Snapshot wieder speichern | 10,00 netto / 1,90 Steuer / 11,90 brutto; Adresse bleibt erhalten |
| A / E | Veraltete Auswahltokens senden; Adresse anschließend entfernen | Keine Änderung des Entwurfs; neue Auswahl erforderlich |
| A / E | Entwurfsdatenaustausch 0,5 h nach Entfernen der CRM-Adresse, dann bewusst aktuelle Adresse auswählen | 20,00 / 3,80 / 23,80; historische Adresse bleibt zunächst erhalten, nur explizite Wahl ersetzt sie |
| A / E | Manuelle/Freitextadresse, geändertes CRM-Standardland, Empfängername ändern | Historische Adressfelder/Modus/Land unverändert; Empfängername separat geändert; Snapshot bei neuen Entwürfen abgewiesen |
| B / E | Headless Chromium, 1024 × 576, Artikel anlegen und deaktivieren durch echte Mausklicks; Rechnung speichern, CRM-Adresse ändern, öffnen, erneut speichern, explizit ersetzen | Artikel, Positionen, Beträge und gespeicherte Adresse bleiben erhalten; neue Adresse nur nach Auswahl; Objekt-Speichern nicht mehr durch Scroll-Aktion überdeckt |
| B | Adressmodus-Wechsel bei 320/360/390/430/1024/1280/1440/1920 px; Scroll-Aktion ohne Icon-Font und bei globaler Suche | Modusfelder sichtbar/aktiv wie erwartet; Scroll-Aktion auf Nicht-Editorseiten funktioniert |

Tests: 67 Business-Document-/Katalog-/HTTP-Tests, 17 Exchange-/Discard-Tests
(im ersten Lauf gab es zusätzlich einen Importfehler der Kompatibilitäts-
Aliasfunktion; Alias wiederhergestellt und Business-Document-Tests danach
erfolgreich), gezielte Chromium-Regressionen, unabhängige QA-Reproduktion
mit drei Entwicklerperspektiven. Kein Nachweis für eine lokal installierte
Electron-/Android-Version. Kein produktiver Datenabgleich. PR #1982 hat
fehlgeschlagene Security-/Dependency-Audits wegen Pillow 13.0.0 /
CVE-2026-137940 ohne angebotene Fix-Version; keine Ausnahme oder Umgehung.
CI dieses Änderungspakets gesondert bewerten.

Offen: Fakturama-Folgebelegkette (F), Ausgabe/Zahlung (G) und synthetischer
Importvergleich (H); weitere Stammdaten-Snapshot-Felder außerhalb der
Buyer-Adresse sind nicht Gegenstand dieses Pakets. Die bei der Review
auffällige direkte Finalisierungsschnittstelle separat auf erneute
Kontakt-Verwaltungsberechtigung prüfen; in diesem PR unverändert.

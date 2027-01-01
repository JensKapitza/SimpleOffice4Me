# Fakturama-Abgleich E – Stammdaten und Rechnungssummen
Stand 01.01.2027, Entwicklungszweig auf Basis von PR #1980.

## Bedienung
- Kontakte → Kontakt/CRM: Kundennummer, Firma, Adresse, Zahlungsbedingungen, Tage und CRM-Notizen speichern. In Finance → Rechnungen → Rechnung erstellen lässt sich ein verwaltbarer Kontakt jetzt auch nach seiner Kundennummer suchen; die Nummer steht zur Unterscheidung im Ergebnis. Die interne CRM-Notiz wird nicht in die Rechnung übertragen.
- Objekte → Rechnung/Artikelstamm: Artikel als Rechnungsposition aktivieren. Rechnungseinheit (z. B. Stunde/HUR) separat zur Lagereinheit auswählen, mehrzeiligen Rechnungstext, Nettopreis und Steuersatz eintragen. Brutto wird nach derselben Logik wie bei einer Rechnungsposition mit Menge 1 berechnet. Netto hat Vorrang; für Brutto-only das Nettofeld leeren. Bei Brutto-only kann sich nach der Cent-Rundung des Nettopreises der effektiv ausgewiesene Bruttowert um einen Cent unterscheiden. Leere Steuerfelder können von der Kategorie erben.
- In Rechnung/Artikel-Suche zeigt das Ergebnis die Rechnungseinheit und übernimmt Text, Einheit, Preis und Steuer. Änderungen an einer ausgewählten Position bleiben Änderungen der Rechnung; sie überschreiben nicht den Artikelstamm.
- Inaktive, gesperrte oder preislich ungültige Artikel werden nicht für neue Positionen angeboten. Direkte veraltete oder manipulierte Anfragen werden ebenfalls abgelehnt. Ein bereits gespeicherter Entwurf bleibt mit seiner ursprünglichen gespeicherten Artikelzeile bearbeitbar, auch nach Deaktivierung/Umbenennung des Artikels. Eine vorhandene Zeile kann pro gespeichertem Entwurfsstand nur einmal verwendet werden; Umordnen und Löschen im Editor sind möglich. Eine bestehende Quelle ist keine Freigabe zur Neuanlage weiterer Zeilen.

## Technische Grenzen
- Keine Lager-Einheit automatisch in E-Rechnungscodes umdeuten. Bestehende Artikel ohne Rechnungseinheit erhalten C62 (Stück), außer bei einem bereits validierten ContextFlow-Code in `fields.invoice_unit`. Neue ContextFlow-Artikel speichern die kanonische Einheit und das alte Custom Field. Lesemigration schreibt keine Bestände um.
- Die Entwurfsnummer der vorhandenen Position dient nur gemeinsam mit der serverseitig kontrollierten Objekt-ID, dem konkreten Entwurf und der vorhandenen Revisionsprüfung als Referenz. Die neue UI, Wiederholungsmaske und interne Entwurfsaustauschroute liefern diese Position-ID. Veraltete API-/Client-Formulare ohne sie werden wie neue Artikelpositionen geprüft. Ausgestellte Rechnungen werden nicht verändert.
- Bei ungültigen früheren Katalogpreisen bleibt der Artikelstamm les- und reparierbar, jedoch nicht für neue Rechnungspositionen auswählbar. Kein automatisches Überschreiben des Altbestands. Nicht im Artikelstammformular sichtbare Bestandsfelder (Anzahl, Lagereinheit, Mindestbestand und Zustand) bleiben bei Bearbeitung erhalten, sofern sie nicht ausdrücklich übermittelt werden.
- Kundenadresse und Firmendaten sind ein gesonderter Bestandsschutz: reproduziert wurde, dass eine Änderung an einer CRM-Adresse mit gleicher Auswahl-ID bei einem existierenden Entwurf nach erneutem Speichern dessen Adresse ändern kann. Diese Adressübernahme ist in diesem PR noch **nicht** korrigiert. Ebenso offen: serverseitige Grenzen für das CRM-Zahlungsziel, falls ungültige Stammdaten vorliegen.

## Synthetische TEST-Fälle (keine echte Rechnung finalisiert oder verschickt)
| Fall | Soll | Ist |
| --- | --- | --- |
| Kundennummer TEST-K-123, TEST GmbH, Anschrift, 30 Tage, Notiz | persistiert, Suche, keine Notiz in Rechnung | HTTP erfolgreich; 31.12.2026 → 30.01.2027 |
| TEST Support, HUR, mehrzeilige Beschreibung, 60 EUR, 19 % | Picker + Entwurf tragen die Stammdaten | HTTP und Chromium erfolgreich |
| 60 EUR Leistung − 35 EUR Abzug, jeweils 19 % | 25,00 netto / 4,75 Steuer / 29,75 brutto | exakt gespeichert, wieder geöffnet und kontrolliert |
| 25 EUR, 0 % | 25,00 / 0,00 / 25,00 EUR | HTTP erfolgreich |
| 60 EUR, 10 % Rabatt, 19 % | 54,00 / 10,26 / 64,26 EUR | HTTP erfolgreich |
| Artikel ändern und deaktivieren | gespeicherte Zeile unverändert; neue Bezugnahme verweigert | HTTP und Chromium erfolgreich |
| Ungültige Preise/Einheit, doppelte gespeicherte Zeilen-ID | keine neue Speicherung | HTTP erfolgreich |
| Altdaten/Preisgrenzen | isolierter defekter Artikel blockiert nicht den gesamten Katalog; exakt gleiche Centrechnung | gesonderte Regressionstests |

Chromium 158.0.8127.0 bei 1024 × 576: Artikel angelegt und erneut geöffnet, Kundennummer gesucht, HUR/Text/Preis übernommen, negativen Abzug hinzugefügt, gespeichert, Artikel deaktiviert, Entwurf erneut geöffnet und gespeichert. **Abweichung:** Beim ersten Test blockierte der globale schwebende „Nach oben scrollen“-Button das Zentrum des Objekt-Anlegen-Buttons. Der praktische Tastaturweg (Enter) funktionierte; Mausüberdeckung bleibt offen. Browser-Test ist ein isolierter Entwicklungsbuild, nicht die produktive oder lokal installierte 3-dev-Version.

CI-Kontext: #1980 Ubuntu-Kompatibilität/OSS-Scanner/PR-Regression erfolgreich. Vier noch rote Jobs im Tests/Audit- und Security-Kontext enthielten ausschließlich den weiterhin ungefixt gemeldeten Pillow-Befund CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9. Keine Sicherheitsausnahme verlängert, kein Audit-Bypass, kein Merge.

Nächster sinnvoller Schritt: Bestandsschutz der Rechnungsadresse und Bedienhindernis beseitigen; danach F/G/H (Belegkette, Ausgabe/Zahlung, Import) praktisch weiterprüfen. Vollständige Fakturama-Ablösung, E-Rechnungsvalidierung und Produktivdatenmigration sind dadurch nicht nachgewiesen.

Verifikation: 102 Python-Regressionstests während der Implementierung, 22 gezielte Tests einschließlich HTTP/ACL/Entwurfsaustausch, 41 abschließende Katalog-/Objekt-/ContextFlow-Tests (überlappende Testmengen), 9 JavaScript-Rechentests, abschließender Chromium-Test erfolgreich. Keine vollständige lokale Gesamtsuite. Richtlinien-, Datei-/Funktionsgrößen- und Diff-Prüfung durchgeführt.

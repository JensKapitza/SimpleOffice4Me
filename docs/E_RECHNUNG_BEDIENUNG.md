# E-Rechnung: Bedienung und Fehlerbehebung (XRechnung)

Eine Rechnung, eine Nummer, zwei Formate: Das ZUGFeRD-PDF (hybrid, mit
eingebetteter XML) und die XRechnung-XML entstehen aus demselben
eingefrorenen Rechnungsdatensatz. Die Freigabe ist ein bewusster,
protokollierter Akt nach der Finalisierung.

## Ablauf

1. **Entwurf anlegen** wie gewohnt (Positionen, Preise, Steuern).
2. **E-Rechnungswerte ergänzen** (Rechnungseditor):
   - Käuferreferenz (BT-10, z. B. Leitweg-ID) – Pflicht.
   - Elektronische Adresse des Verkäufers (BT-27, Scheme + Kennung) – Pflicht.
   - Optional: E-Adresse des Käufers, Bestell-/Vertragsreferenz,
     Leistungszeitraum, Steuerkategorie je Position, Befreiungsgrund,
     Kontenzuordnung.
3. **Vorabprüfung** (Schaltfläche auf der Rechnungsseite): Prüflauf ohne
   Speicherung – zeigt feldgenau, was noch fehlt oder ungültig ist.
4. **Finalisieren**: vergibt die endgültige Rechnungsnummer, friert den
   Snapshot ein (SHA-256) und erzeugt das PDF.
5. **Freigeben** (nur nach Finalisierung): erzeugt die XRechnung-XML aus
   dem eingefrorenen Snapshot, prüft sie mit dem KoSIT-Validator, gleicht
   die kaufmännischen Inhalte mit dem Archiv-PDF ab und legt XML plus
   Prüfprotokoll revisionssicher ab.
6. **Herunterladen**: PDF (bestehender Download) und XRechnung-XML
   (E-Rechnungs-Karte); **Protokoll** einsehen (Prüfer, Ergebnis, Hashes).

## Entwurf außerhalb von SimpleOffice bearbeiten

1. Im gespeicherten Entwurf **Entwurf exportieren (JSON)** wählen.
2. In der Datei die gewünschten Kopfdaten oder Positionswerte bearbeiten.
   Bestehende Positionen nicht umsortieren oder entfernen; das geht im
   Rechnungseditor. Der Export enthält keine Bankdaten.
3. Die Datei beim selben Entwurf hochladen. **Import prüfen** zeigt Änderungen
   und neu berechnete Beträge. **In Entwurf übernehmen** speichert sie erst
   nach der Bestätigung. Finalisieren und Freigeben bleiben getrennte Schritte.

Hat sich der Entwurf inzwischen geändert, erst neu exportieren. Ist eine
verknüpfte Projektleistung oder ein Abrechnungstermin nicht mehr verfügbar
oder abrechenbar, bleibt der Entwurf unverändert. Die betroffene Position im
Rechnungseditor prüfen und danach einen neuen Export verwenden.

## Grundsätze

- Erneute Freigabe derselben Rechnung liefert dasselbe Ergebnis
  (keine neue Nummer, keine zweite Forderung).
- Korrekturen nach Finalisierung nur über Gutschrift/Korrekturbeleg
  mit eigener Nummer und Originalreferenz – niemals durch Ändern des
  Snapshots.
- Zahlungen werden der einen offenen Forderung zugeordnet; Freigabe und
  Zahlungseingang ändern einander nicht.

## Fehlerbehebung

| Meldung | Ursache | Abhilfe |
|---|---|---|
| Käuferreferenz (BT-10) fehlt | Pflichtfeld leer | Im Entwurf ergänzen, erneut finalisieren, dann freigeben |
| Elektronische Adresse des Verkäufers fehlt | BT-27 unvollständig | Scheme-ID (z. B. EM) und Kennung in den Firmendaten/im Entwurf pflegen |
| USt-IdNr. ungültiges Format | z. B. Tippfehler | Format Ländercode + Zeichen (z. B. DE123456789); Leerzeichen sind erlaubt |
| KoSIT-Validator nicht verfügbar | Java oder Validator fehlt | Java 11+ installieren, `tools/install_xrechnung_validator.py` ausführen; ohne Prüfer gibt es keine Freigabe |
| KoSIT-Prüfung abgelehnt | Regelverstoß in der XML | Protokoll lesen, Feld im Entwurf korrigieren, erneut finalisieren |
| Snapshot-Hash-Abweichung | Datei nachträglich verändert | Freigabe blockiert; Datei aus Backup wiederherstellen, Vorgang dokumentieren |
| PDF↔Abgleich weicht ab | Generator-/Datenfehler | Nicht freigeben; Administrator informieren (Protokoll sichern) |
| Archivierte XRechnung weicht ab (Download blockiert) | XML nachträglich verändert | Download bleibt gesperrt; aus Backup wiederherstellen |
| Zugriff verweigert / nicht gefunden | Keine Kontaktberechtigung | Freigabe durch berechtigte Person anfordern |

## Technische Nachweise (für Prüfer)

- Protokolldatei je Rechnung: Validatorversionen (XRechnung 3.0.2,
  KoSIT 1.6.3, Config 2026-08-31), KoSIT-Ergebnis, SHA-256 von Snapshot,
  XML und Archiv-PDF, Zeitstempel, Benutzer, Prüfschritte.
- Rechnungsverlauf: Ereignisse `snapshot_finalized`, `issued`,
  `einvoice_released`; Audit-Einträge enthalten nur technische
  Minimaldaten (Nummern, Hashes), keine Inhaltsdaten.
- Validatorbasis: siehe `docs/XRECHNUNG_VALIDATION.md`;
  Lückenanalyse: siehe `docs/E_RECHNUNG_GAP_ANALYSE.md`.

### Freigabe-PDF zur Abstimmung

In der Detailansicht eines Entwurfs **Zur Freigabe markieren**, dann
**Freigabe-PDF herunterladen**. Die PDF dient zum manuellen Weitergeben.
Jede Seite trägt „Keine Rechnung – nicht zahlen“. Die Datei enthält
Adressblock, sichtbare Rechnungspositionen und Summen, aber keine
Rechnungsnummer, Bankverbindung, Projektverknüpfungen, internen Anmerkungen
oder E-Rechnungs-XML. Vor dem Versand bitte die sichtbaren Freitexte prüfen.
Die Freigabe-PDF nutzt das Standardlayout ohne hochgeladene Vorlagendatei.

**Zurück zum Entwurf** nimmt die Freigabe zurück. Auch ein speichernder
Bearbeitungsschritt oder bestätigter JSON-Import beendet die Freigabe:
Die geänderte Fassung muss erneut markiert werden. Festschreiben,
endgültige Rechnungsnummer, Archivdateien und Zustellung bleiben getrennt.
Das Herunterladen verschickt nichts und erzeugt keine Buchung.

### Eine festgeschriebene Rechnung als Kunden-ZIP

**Kundenrechnung (ZIP)** in der Detailansicht lädt ausschließlich die
archivierte Rechnungs-PDF und, falls bereits separat freigegeben, die
XRechnung-XML herunter. Eine in der PDF eingebettete ZUGFeRD-Datei bleibt
unverändert in der PDF. Interne Entwurfsdaten, Protokolle und Buchungen sind
nicht Bestandteil des ZIP. Bei einer Abweichung im archivierten
Freigabestand wird kein unvollständiges Paket gespeichert oder ausgeliefert.

### Internes Bearbeitungspaket

**Internes Bearbeitungspaket (ZIP)** im Rechnungsentwurf enthält nur
`Rechnungsentwurf.json`. Es ist nicht zum Versand an Kunden gedacht.
Bearbeitete JSON oder ein ZIP mit genau dieser Datei wieder im selben
Entwurf hochladen. Der Import zeigt eine Vorschau und schreibt erst
nach Bestätigung. Bei fehlendem, inzwischen verändertem oder
festgeschriebenem Entwurf findet kein Überschreiben statt.

### Internen Entwurf als Vorlage für eine neue Rechnung verwenden

**Interne Vorlage exportieren (nur Positionen)** gibt ausschließlich die
wiederverwendbaren Positionsfelder aus. Für eine festgeschriebene Rechnung
stammen diese aus dem archivierten, geprüften Rechnungsdatenstand.
Alternativ kann ein vorhandenes internes Bearbeitungs-ZIP verwendet werden.

Beim gewünschten Empfänger **Neue Rechnung** öffnen und unter **Interne
Vorlage verwenden** hochladen. Es wird nur die Eingabemaske vorbereitet.
Empfänger, Absender, Rechnungs- und Leistungsdaten, endgültige Nummer,
Verknüpfungen und Zahlungsstatus werden nicht aus der Ursprungsrechnung
kopiert. Beträge und Steueransätze für den neuen Vorgang prüfen und dann
den neuen Entwurf bewusst speichern. Der ursprüngliche Beleg bleibt stehen.
Die Währung der Vorlage bleibt vorausgewählt, damit Beträge nicht
versehentlich in einer anderen Währung interpretiert werden.

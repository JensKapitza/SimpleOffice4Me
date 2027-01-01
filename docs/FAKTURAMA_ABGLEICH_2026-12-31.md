# Fakturama-Abgleich: erster Entwicklungs- und Prüfbatch

Stand 31.12.2026; Ausgangsbasis main `8051f323`, lokaler Quellcode-Teststand (nicht identisch nachgewiesen mit installiertem 3-dev). Teil von #1865. Alle neu angelegten Testdaten waren synthetisch und in temporären Testbeständen isoliert. Keine Rechnung wurde im neuen Praxisablauf finalisiert oder verschickt.

## Ergebnisse gegenüber dem Prüfauftrag

| Auftrag | Ergebnis in diesem Paket | Beleg / Abgrenzung |
| --- | --- | --- |
| A – Entwurf | Teilweise praktisch erfolgreich | Bei fehlender Vorlage ist der Button bewusst deaktiviert; Hinweis ergänzt. Vorlage und Firmenkonto im Testbestand konfiguriert. Manuelle Adressvalidierung mit ungültigem Land löst einen Fehler aus; Eingaben bleiben im Editor. Korrektur, Entwurf speichern, Übersicht, erneut öffnen erfolgreich. Der Browser prüfte Abbrechen und Verwerfen über die Rechnungsübersicht; Speichern ist als dritte Wahl vorhanden. F5 und Fensterschließen verwenden weiterhin die native Leave-/Stay-Abfrage, nicht den neuen Dreifachdialog. Die Ursache des früher beobachteten Stillstands in der installierten App ist nicht bewiesen. |
| B – Alltagstauglichkeit | Praktisch erfolgreich im geprüften Umfang | Browser testet 320, 360, 390, 430, 1024×576, 1280, 1440 und 1920 px, sichtbare und bei 1024+ ausreichend breite Menge-/Preisfelder, freie Position, mehrzeiligen Text. Gespeicherte Tätigkeitsbeschreibung inklusive Zeilenumbrüchen erneut geladen. Entwurf-PDF enthält beide Textzeilen. Separate Fahrtzeit als eigene, fachlich konfigurierte Position bleibt ungeprüft. |
| C – Work → Entwurf | Praktisch erfolgreich im geprüften Umfang | Neue TodoStore-Aufgabe, 15 Minuten, offene Aufgabe nicht abrechenbar; nach Abschluss Position sichtbar. Direkter Weg aus Work über Kundenauswahl und gezielte Projektauswahl; HUR 0,25 × 40 EUR, 19 % = 10,00/1,90/11,90 EUR. Browser prüft Auswahl, Preis, erneutes Öffnen, Doppeleintrag im Editor und Ablehnung/Erhalt von Eingaben. HTTP prüft Zeitgruppe und gespeicherten Gruppenbezug. Unit-Tests: fremder Akteur darf VTODO-Einträge/Gruppen nicht übernehmen, bereits fakturierte Buchung nicht erneut gruppierbar, bereits fakturierte Komponenten blockieren Gruppe. Preis wird bewusst eingegeben; Steuer muss geprüft werden. Keine automatische Preisfindung/Vertragszuordnung. Konkurrierende Entwürfe können dieselbe Quelle enthalten; finale Prüfung unter dem vorhandenen Billing-Lock blockiert doppelte Fakturierung, eine Reservierung zwischen Entwürfen fehlt. |
| D – Vertragsabrechnung | Offen | Kontingent 36 h, Rest 2,75 h, Übertrag, Fahrpauschale und Gutschrift sind separat im Vertrags-Epic zu prüfen/implementieren. |
| E – Stammdaten / weitere Beträge | Offen | Weitere Mehrzeilen-, Rabatt-, 0%- und negative Abzugsfälle sowie Stammdaten-Lifecycle noch nicht im neuen End-to-End-Ablauf geprüft. |
| F – Belege / Status | Offen | Angebot, Auftrag, Bestätigung, Rechnungskorrektur, Mahnung, Historie und Archiv sind separat zu prüfen. |
| G – Ausgabe / Zahlung | Teilweise technisch geprüft | Nur PDF-Vorschau eines gespeicherten Entwurfs mit beiden Beschreibungsteilen geprüft. Keine finalisierte Rechnung, Zahlungen, produktive Mail, PDF/A- oder ZUGFeRD-Validierung im neuen Testablauf. |
| H – Übernahme | Offen | Fakturama-CSV-Preview existiert im Admin-Bereich; vollständige Übernahme und Belegketten nicht nachgewiesen. |
| I – Kontext | Teilweise dokumentiert | #1865 bleibt offen; keine Aussage über vollständige Fakturama-Ablösung. |

## Quellcode und Grenzen

- Work-Billing, JSON, Rechnungspicker und Validierung verwenden jetzt die aktuelle autorisierte VTODO-Projektion, sofern die Projektliste existiert. Vor Migration bleibt Legacy-Leseweg erhalten. Interne Einzelbuchungsnotizen sind kein Rechnungstext; Gruppenkomponenten bleiben privat. Eine Gruppe ist nur abrechenbar, wenn ihre Bestandteile sichtbar und abgeschlossen sind.
- Die Quelle (Projekt-ID, Typ, ID) bleibt im Entwurf. Die serverseitige Prüfung verhindert doppelte Referenzen im selben Entwurf; finale Quellenprüfung und Gruppenbildung verwenden den vorhandenen Projekt-Billing-Lock. Erweiterte Dublettenerkennung berücksichtigt auch die Bestandteile einer Gruppe. Bestehende Projekt-/Kontakt-Stammdaten werden nicht dupliziert.
- Die fehlende Rechnungsvorlage und unvollständiger Rechnungssteller werden angezeigt. Nach abgelehntem Speichern wird nur eine Allowlist editierbarer Formulardaten als escaped JSON in derselben privaten Antwort zurückgegeben; kein neues Draft-Objekt, keine Schreiboperation, keine Wiederverwendung des CSRF- oder Versions-Tokens aus der Fehlerantwort. Der vorhandene CSRF- und Kontakt-Berechtigungspfad bleibt erhalten. Der explizite Rückweg zur Übersicht verwendet den vorhandenen Unsaved-Guard und eine bewusste Benutzerentscheidung. Konflikte mit einer gleichzeitig geänderten Revision und sonstige Navigation/Fensterschließen sind separate Prüfungen.
- Positionskarten verwenden die verfügbare Breite; Beschreibungen sind mehrzeilige Textfelder. Eingehende CRLF/CR werden zu LF normalisiert. Beide PDF-Renderer escapen jede Textzeile vor Einfügen eines Zeilenumbruchs. Die vorhandene Geldberechnung auf dem Server bleibt maßgeblich; die Browser-Vorschau für komplexe Cent-Rundung wird in E weiter geprüft.

## Automatisierte Verifikation

- 120 lokale Python-Tests (Business Documents, Katalog, Projekt, Projekt-UI, Entwurfsaustausch, Termin-Lifecycle, Firmenkonten, i18n und neue Work-/HTTP-Regressionen) bestanden.
- Zwei echte lokale Chromium-Browsertests bestanden, einer mit acht Viewports, einer mit Work → Entwurf → Fehlerkorrektur → Speichern → Wiederöffnen → Abbrechen/Verwerfen. Chromium 158.0.8127.0 aus separat bereitgestellter Testlaufzeit, nicht aus einer installierten Desktop-App. Die Tests enthalten ausschließlich synthetische Daten.
- Projektpolicy, Python-Datei-/Funktionsgrößen, Compileall, CRA-Pfad-/Evidenzgate, JS-Syntax und Diff-Whitespace geprüft. Vollständige CI und Endgeräteabnahme bleiben separat erforderlich.
- Eine hostweite pip-audit-Prüfung meldete vorbestehende Paketrisiken im Werkzeug-Environment (einschließlich Pillow 13.0.0 und nicht projektkonformem pypdf 6.21.4); dies ist kein Audit des Release-Artefakts. Keine Abhängigkeit oder Ausnahme in diesem Paket geändert.
- Zusätzlich isolierte Auflösung der in `pyproject.toml` definierten Runtime-Abhängigkeiten (u. a. pypdf 7.4.2, cryptography 51.0.1): zehn einschlägige Python-/HTTP-Tests erfolgreich. Der gezielte Audit dieser Umgebung meldet ausschließlich den bestehenden Pillow-13.0.0-Befund CVE-2026-137940 ohne angebotene Fix-Version. Keine Freigabe behauptet.

## Cent-Rundung der Entwurfsvorschau · 01.01.2027

Neue und wieder geladene Positionen verwenden dieselbe Vorschau: Menge auf drei Nachkommastellen, Einzelpreis und Steuersatz auf zwei, danach Netto und Steuer je Position kaufmännisch runden und erst anschließend summieren. Zwei Positionen zu 0,03 EUR bei 19 % ergeben 0,06 EUR netto, 0,02 EUR Steuer, 0,08 EUR brutto (zuvor Steuer 0,01 EUR in der Vorschau). Ungültige Eingaben zeigen einen Strich statt einer scheinbar gültigen Summe. Die Browser-Rechnung ist eine Vorschau; Servervalidierung und gespeicherte Beträge bleiben maßgeblich. Lokale Node-22-Regressionen 4/4 erfolgreich, sieben Dezimalfälle separat mit Python Decimal abgeglichen; Browser-/Hosted-CI offen.

## Ungültige Dezimalbeträge · 01.01.2027

Nicht-endliche Werte (NaN, sNaN, ±Infinity) und nicht darstellbare Positionsbeträge werden serverseitig vor dem Speichern als Validierungsfehler behandelt. Die vorhandene Entwurfsmaske erhält die eingegebenen Werte zur Korrektur. Gültige Beträge, negative Einzelpreise und die Rundung je Position bleiben unverändert. Vier isolierte Python-Tests des neuen Berechnungsmoduls bestanden (32 Unterfälle); der erweiterte HTTP-Test und die vollständige CI sind noch ausstehend. Kein produktiver Beleg erzeugt.

## Mengenpräzision · 01.01.2027

Eine positive Menge, die bei kaufmännischer Rundung auf drei Nachkommastellen zu null wird (z. B. 0,0004), ist ungültig. Server und Vorschau lehnen sie ab; 0,0005 bleibt wie bisher als 0,001 zulässig. Keine Änderung der Geld- oder Steuerrundung. Isolierte Python- und Node-Regressionen auf den hash-identischen Ausgangsmodulen vor dem Fix fehlgeschlagen und danach bestanden; HTTP-Fall ergänzt, vollständige CI offen.

## Summenpräzision · 01.01.2027

Netto-, Steuer-, Brutto- und Steuersatzgruppensummen werden mit ausreichender temporärer Dezimalpräzision addiert; erst die endgültigen Beträge werden auf die bisherige speicherbare Präzision geprüft. Auch bei großen sich aufhebenden Positionen gehen keine Cent durch Zwischensummen verloren. Nicht darstellbare Summen werden im Entwurfseditor als Validierungsfehler zurückgegeben, ohne einen Entwurf anzulegen. Drei isolierte Python-Regressionen bestanden (zuvor ein falscher Centbetrag und vier Decimal-Ausnahmen); der ergänzte HTTP-Fall und die vollständige CI sind offen. Die Browser-Grenzen werden im folgenden Abschnitt behandelt; Servervalidierung bleibt maßgeblich.

## Betragsgrenzen der Vorschau · 01.01.2027

Die Vorschau prüft die 28-stellige Standard-Dezimalpräzision für quantisierte Menge, Preis, Steuersatz, Positionsbeträge sowie endgültige Netto-, Steuer-, Brutto- und Steuersatzgruppensummen. Zwischenzeitlich zu große Summen dürfen sich weiterhin exakt aufheben; bei nicht darstellbaren Beträgen erscheint ein Strich statt einer irreführenden Zahl. Zwei neue Node-Regressionen auf dem blob-identischen Ausgangscode rot, nach dem Fix 7/7 Tests grün. Keine Änderung der Servervalidierung. Extremwerte mit Rundung in den serverseitigen Zwischenschritten und vollständiger Browser-/HTTP-Lauf bleiben getrennt zu prüfen.

## Exakte Positionszwischenrechnung und Rabatt-Speicherung · 01.01.2027

Rabatt und Steuer werden ohne vorzeitige Rundung der Zwischenprodukte berechnet; erst der Positionsbetrag und die Steuer werden kaufmännisch auf Cent gerundet. Die bisherige 28-stellige Grenze für gespeicherte Beträge bleibt bestehen. Rabatte werden ohne kontextabhängiges Decimal.normalize exakt in Dezimalschreibweise gespeichert. Eingabe und gespeicherter Rabatt sind auf 64 Zeichen begrenzt; Exponentenschreibweise maximal ±32, wie in der Vorschau. Die Vorschau lehnt ebenfalls Eingaben ab, die beim Ausschreiben die Grenze überschreiten würden. Dadurch bleibt die Position nach dem Wiederöffnen berechenbar. Isoliert: Python 3/3, Node 2/2; ursprünglicher Code zeigte sieben Python-Unterfallfehler und einen Node-Fehler, Syntaxprüfungen erfolgreich. Vollständige HTTP-/Browser-/Hosted-CI offen.

## Vorzeichen des Steuersatzes · 01.01.2027

Negative Steuersätze werden vor der Cent-Rundung abgelehnt, auch wenn sie auf null gerundet würden. Exakt null (auch mit negativem Vorzeichen) wird als 0.00 gespeichert; positive Rundung bleibt unverändert. Damit entspricht die Serverprüfung der Vorschau und vermeidet eine negative Null in der Steuergruppe neuer Positionen. Keine Altdatenmigration. Isoliert auf blob-identischem Ausgangsmodul: zwei Python-Regressionen mit fünf zuvor fehlschlagenden Unterfällen, danach 2/2 grün; Syntaxprüfung bestanden. Vollständige HTTP-/Export-/Hosted-CI offen.

## Einheitliche Eingabegrenzen · 01.01.2027

Menge, Einzelpreis, Steuersatz und Rabatt verwenden serverseitig die bereits in der Vorschau gültige Dezimalsyntax (ASCII-Ziffern, Komma oder Punkt, optionaler Exponent ±32, maximal 64 Zeichen nach Trimmen). Zuvor akzeptierte Python unter anderem Unterstriche, Unicode-Ziffern und extrem kleine Exponenten, die die Vorschau ablehnte. Die gemeinsam genutzten Geld- und Mengenhelfer außerhalb dieser Positionsvalidierung bleiben unverändert. Drei isolierte Python-Tests bestanden, davor 13 fehlschlagende Unterfälle auf dem Originalblob; Syntaxprüfung bestanden. Vollständige HTTP-/Browser-/Hosted-CI offen.

## Vollständigkeit von Rechnungspositionen · 01.01.2027

Eine übermittelte freie Position ohne aussagefähigen Beschreibungstext (auch nur Leerzeichen oder fehlendes Feld) wird mit ihrer Positionsnummer abgelehnt, statt beim Speichern unbemerkt zu verschwinden. Die vorhandene Fehlerkorrektur erhält beide Positionen und Beträge. Die bisherige Beschreibung aus einem gültigen Katalogartikel bleibt als Fallback zulässig. Keine Migration und keine Änderung der Betragsberechnung. Isolierter Python-Red/Green-Test des unveränderten bzw. korrigierten Funktionsausschnitts mit Testdoubles für Formular, Katalog und Betragsberechnung: vier Fehlerunterfälle vorher, danach 4/4 Methoden erfolgreich. HTTP-Regression ergänzt; vollständige HTTP-/Hosted-CI offen.

## Leere Pflichtbeträge · 01.01.2027

Leere Preis- und Steuersatzfelder werden in der Vorschau nicht mehr als null berechnet. Die Positions- und Rechnungssummen bleiben bis zur Korrektur als Strich sichtbar. Der serverseitige Positionsrechner lehnt leere Pflichtbeträge ab; ausdrücklich eingegebene Nullbeträge, ein leerer optionaler Rabatt und die allgemeinen Geldhelfer bleiben unverändert. Bestehende vorgelagerte Katalog-Fallbacks und Formular-Defaults sind nicht Teil dieses Fixes. Zwei isolierte Python- und zwei Node-Tests auf den blob-identischen Ausgangsmodulen: vier Python-Unterfälle und beide Node-Tests vor Fix fehlgeschlagen, danach alle vier Methoden erfolgreich. HTTP-Regression ergänzt; Vollcheckout DNS-blockiert, vollständige Hosted-CI noch offen.

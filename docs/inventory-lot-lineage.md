# Lagerherkunft und Massenbilanz

Der Baustein prüft und protokolliert Herkunfts- und Gewichtsnachweise. Er bucht keine physischen Bestandsmengen, Lagerorte oder Finanzbelege.

- **Wareneingang:** Bestellte gegen eingegangene Nettomasse. Fehlende Messung bedeutet offene Bilanz. Diese Differenz nicht als Lagerverlust zählen.
- **Verarbeitung:** Tatsächlichen Eingang mit dokumentierten Ausgängen, Bestand und ausdrücklich erfassten Verlusten vergleichen. Stückzahl ist kein Gewicht. Gramm sind die exakte interne Einheit. Standardtoleranz 4 % inklusiv, bei Bedarf in der Anwendung konfigurierbar machen.
- **Herkunft:** Exakte Los-IDs als gerichtete Kanten verwenden: Palette → Kiste → Mainboard → RAM. Standortcodes dürfen sich ändern und sind keine Los-IDs. Ab Los vorwärts betroffene Teile finden und vom Teil zurück zur Quelle gehen.
- **Provenienz:** Nur bei genau einem offenen Ausgang und gesicherter Eingangs-/Ausgangsbasis einen Rest ableiten. Bei 100 kg Eingang und 60 kg Schrott ist der Rest 40 kg, gekennzeichnet als „Berechnet“. Diese Zahl ist keine Kontrollmessung. Die Ansicht trennt Eingegeben / Gewogen / Berechnet / Geschätzt und zeigt Quellen, Zeitpunkt und Akteur. Eine spätere Wiegung ist ein neues Ereignis, keine Überschreibung.
- **Anbindung:** Bestehenden Objekt-/Standortbestand verwenden. Bestätigte Wareneingänge, Teilungen, Zerlegungen, Verkäufe und Recycler-Belege nach eindeutiger Vorgangs-ID mitbuchen, ohne Doppelerfassung. Korrekturen als nachvollziehbare Gegenereignisse. Berechnung, Historie, Mengenbuchung und Finanzbelege nicht vermischen.

```sh
python -m unittest discover -s tests -p test_lot_mass_balance.py -v
```

## Internes Vorgangsprotokoll

`LotMovementLog` nimmt bestätigte Wareneingänge, Ganzlos-Teilungen und spätere Wiegungen unter dem vorhandenen Schreiblock des LibraryStore an. Die Einträge liegen im bestehenden Lagerzustand; Artikel- und Standortzuordnungen bleiben unangetastet. Eine frische Vorschau bindet Akteur, Ausgangslos, Eingaben und Toleranz an den späteren Schreibvorgang. Ein wiederholter identischer Vorgang verwendet denselben Eintrag; dieselbe Kennung mit anderen Daten ist ein Konflikt. Dasselbe Ausgangslos kann nicht parallel zweimal aufgeteilt werden. Bei offenem oder unzulässigem Ergebnis bucht der Baustein nicht. Die 40-kg-Berechnung bleibt im Teilungseintrag stehen, selbst wenn eine spätere Wiegung z. B. 38,5 kg ergibt.

In **Bibliothek → Chargen und Gewichte** wählen Admins ein vorhandenes Inventarobjekt. Für einen aktiven berechneten Rest erscheint **Nachwiegung prüfen**. Die Vorschau zeigt altes und gewogenes Nettogewicht sowie die Differenz (Messung minus Berechnung). Erst die separate Bestätigung protokolliert die Wiegung. Wenn inzwischen eine andere Wiegung oder Teilung gebucht wurde, ist die Vorschau nicht mehr gültig. Unter **Nachwiegungen und frühere Gewichte** bleiben die alte Berechnung, ihre Quellen und die neue Wiegung mit Zeitpunkt und Akteur sichtbar. Die Differenz ist ein Vergleich der beiden Losgewichte, keine rückwirkende Änderung der Teilungsbilanz.

Automatische Bestandsbuchungen sind nicht freigeschaltet. Die bestehenden Wareneingangs-/Lagerworkflows und Belege bleiben in ihren jeweiligen Modulen.

```sh
python -m unittest discover -s tests -p 'test_lot_*.py' -v
```

## Umverpacken ist keine Herstellung

Ein vorhandenes Los, das lediglich in eine andere Kiste oder auf einen anderen Ladungsträger gelegt wird, behält ID, Ursprungsbeleg und Gewicht. Das Protokoll speichert alten/neuen Lagerort, Zeitpunkt und Akteur separat. Ein gemeinsam genutzter oder fremder Ladungsträger wird dadurch nicht zum Lieferanten des Materials. Erst eine echte Teilung/Umwandlung mit neuen materiellen Ausgängen erzeugt Herkunftskanten. Diese Unterscheidung ist am Ereignismodell von GS1 orientiert ([Aggregation](https://ref.gs1.org/epcis/AggregationEvent), [Transformation](https://ref.gs1.org/epcis/TransformationEvent)); das ist keine EPCIS-Integration. Beim bestehenden Einlagerungs- und Entnahmescan protokolliert der Bibliotheksspeicher für ein aktives Los den tatsächlichen Wechsel zwischen Lagerorten, mit Akteur, Zeitpunkt und alter/neuer Standort-ID. Die kanonische Zuordnung und ihr Nachweis werden gemeinsam gespeichert; derselbe Standort erzeugt keinen weiteren Bewegungseintrag. Eine fehlgeschlagene Spiegelung, die zur Rückbuchung führt, bleibt als Rückbewegung sichtbar. Die Losansicht trennt Lagerbewegungen von Materialherkunft. Es werden keine historischen Lagerbewegungen zurückgerechnet und keine Lagerbestände doppelt verwaltet.

## Abgabe an Verwerter dokumentieren

Vom aktiven Los aus einen vorhandenen verwaltbaren Kontakt und einen zuvor mit dem Inventarobjekt verknüpften Beleg auswählen. Die bestätigte Vorschau speichert Objekt, Kontakt, Dokument-ID, dokumentierten Dateistand, Gewicht zum Zeitpunkt der Bestätigung und Akteur. Eine geänderte Auswahl oder ein entfernter Beleg widerlegt die Vorschau. Die Ansicht zeigt Metadaten weiterhin nur bei bestehendem Zugriff und unverändertem Beleg. Kein Versand, keine Änderung von Bestand, Rechnung oder Zahlung; der Verwertungsnachweis ist noch keine vollständige Abrechnung oder Ausbuchung.

## Tatsächliche Übergabe und Chargenbestand

Liegt ein Los auf einem Regal, zuerst mit dem vorhandenen Scanner entnehmen. Bis zur separat bestätigten Übergabe gilt es weiterhin als verfügbarer Chargenbestand. Dann mit verwaltbarem Empfänger bestätigen; eine erneute Lagerbewegung oder Gewichtsänderung seit der Vorschau sperrt sie. Diese Reihenfolge nutzt die bestehende Regalzuordnung und vermeidet eine zweite, inkonsistente Ortsspeicherung. Übergebene Lose bleiben in der Herkunft sichtbar, können aber nicht erneut eingelagert, gewogen oder geteilt werden. Der Beleg kann vorher oder danach ergänzt werden und zieht nichts erneut ab. Die Summe gilt für den Chargenbaum, nicht für das allgemeine Stückzahlfeld. Berechnete Anteile bleiben gekennzeichnet. Ist das vollständige Los tatsächlich zurück, kann ein Admin im Los nach Grundauswahl eine physische Rücknahme prüfen und getrennt bestätigen. Die frühere Übergabe bleibt mit Zeitpunkt, Gewicht und Akteur in der Historie. Erst danach ist normales Einlagern wieder möglich; es wird kein Standort automatisch gesetzt. Eine Rücknahme ist weder eine Stornierung einer fälschlich erfassten Übergabe noch eine Teilrückgabe oder neue Wiegung. Diese Fälle bleiben getrennt offen.

In der Ereigniskette zeigt **Noch ungeprüft** alle Prüfhinweise der Lieferung,
für die noch kein bestätigtes Prüfergebnis vorliegt. Eine bloße Vorschau
entfernt keinen Hinweis. Auch ein Ergebnis „nicht bestimmbar“ zählt als
dokumentierte Prüfung, nicht als behobener Schaden. Unter **Nur Prüfhinweise**
bleiben diese Fälle sichtbar; **Alle Ereignisse** zeigt die frühere Historie.


Ein Treffer bei der Suche nach internem Aktenzeichen öffnet den exakten
Prüfhinweis im betreffenden Los. Das gilt auch, wenn der Hinweis erst auf
einer späteren Seite steht. Die Adresse enthält nur interne Kennungen,
nicht das Aktenzeichen. Die Aktion liest, sie bucht nichts.

Gibt es mehr als 25 Hinweise zum selben Aktenzeichen, öffnet **Ältere
Treffer zum selben Aktenzeichen** die nächste Ergebnisseite. Neu hinzukommende,
neuere Hinweise verschieben den bereits erreichten Punkt nicht. Die Anwendung
ermittelt dasselbe Aktenzeichen aus der internen letzten Ereigniskennung.

Jeder Treffer zeigt sofort **Noch ungeprüft** oder das zuletzt bestätigte
Prüfergebnis. Die Suchliste zeigt keine Prüferidentität; frühere Prüfergebnisse
stehen weiterhin im Verlauf. Die Suche verändert weder Bewertung noch Bestand.
Es erscheint weder in der Adresse noch in der Ergebnisform.

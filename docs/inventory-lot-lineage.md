# Lagerherkunft und Massenbilanz

Dieser Baustein berechnet eine Vorschau. Er erstellt noch keine Bewegungsbuchung und verarbeitet keine produktiven Daten.

- **Wareneingang:** Bestellte gegen eingegangene Nettomasse. Fehlende Messung bedeutet offene Bilanz. Diese Differenz nicht als Lagerverlust zählen.
- **Verarbeitung:** Tatsächlichen Eingang mit dokumentierten Ausgängen, Bestand und ausdrücklich erfassten Verlusten vergleichen. Stückzahl ist kein Gewicht. Gramm sind die exakte interne Einheit. Standardtoleranz 4 % inklusiv, bei Bedarf in der Anwendung konfigurierbar machen.
- **Herkunft:** Exakte Los-IDs als gerichtete Kanten verwenden: Palette → Kiste → Mainboard → RAM. Standortcodes dürfen sich ändern und sind keine Los-IDs. Ab Los vorwärts betroffene Teile finden und vom Teil zurück zur Quelle gehen.
- **Provenienz:** Nur bei genau einem offenen Ausgang und gesicherter Eingangs-/Ausgangsbasis einen Rest ableiten. Bei 100 kg Eingang und 60 kg Schrott ist der Rest 40 kg, gekennzeichnet als „Berechnet“. Diese Zahl ist keine Kontrollmessung. In einer späteren Oberfläche Herkunft einzeln zeigen: Eingegeben / Gewogen / Berechnet / Geschätzt plus Quellen, Formel, Zeitpunkt und Akteur. Eine spätere Wiegung ist ein neues Ereignis, keine Überschreibung.
- **Anbindung:** Bestehenden Objekt-/Standortbestand verwenden. Bestätigte Wareneingänge, Teilungen, Zerlegungen, Verkäufe und Recycler-Belege nach eindeutiger Vorgangs-ID mitbuchen, ohne Doppelerfassung. Korrekturen als nachvollziehbare Gegenereignisse. Berechnung, Historie, Mengenbuchung und Finanzbelege nicht vermischen.

```sh
python -m unittest discover -s tests -p test_lot_mass_balance.py -v
```

## Internes Vorgangsprotokoll

`LotMovementLog` nimmt bestätigte Wareneingänge, Ganzlos-Teilungen und spätere Wiegungen unter dem vorhandenen Schreiblock des LibraryStore an. Die Einträge liegen im bestehenden Lagerzustand; Artikel- und Standortzuordnungen bleiben unangetastet. Eine frische Vorschau bindet Akteur, Ausgangslos, Eingaben und Toleranz an den späteren Schreibvorgang. Ein wiederholter identischer Vorgang verwendet denselben Eintrag; dieselbe Kennung mit anderen Daten ist ein Konflikt. Dasselbe Ausgangslos kann nicht parallel zweimal aufgeteilt werden. Bei offenem oder unzulässigem Ergebnis bucht der Baustein nicht. Die 40-kg-Berechnung bleibt im Teilungseintrag stehen, selbst wenn eine spätere Wiegung z. B. 38,5 kg ergibt.

Keine Routen oder automatischen Bestandsbuchungen freigeschaltet. Für die spätere Anwendung müssen Berechtigung und bestätigte Ereignisse an bestehenden Wareneingangs-/Lagerworkflows angebunden werden. Bestehende Belege bleiben in ihren jeweiligen Modulen.

```sh
python -m unittest discover -s tests -p 'test_lot_*.py' -v
```

## Umverpacken ist keine Herstellung

Ein vorhandenes Los, das lediglich in eine andere Kiste oder auf einen anderen Ladungsträger gelegt wird, behält ID, Ursprungsbeleg und Gewicht. Das Protokoll speichert alten/neuen Lagerort, Zeitpunkt und Akteur separat. Ein gemeinsam genutzter oder fremder Ladungsträger wird dadurch nicht zum Lieferanten des Materials. Erst eine echte Teilung/Umwandlung mit neuen materiellen Ausgängen erzeugt Herkunftskanten. Diese Unterscheidung ist am Ereignismodell von GS1 orientiert ([Aggregation](https://ref.gs1.org/epcis/AggregationEvent), [Transformation](https://ref.gs1.org/epcis/TransformationEvent)); das ist keine EPCIS-Integration. Die Anbindung an tatsächlich bestätigte Umbuchungen bleibt separat offen.

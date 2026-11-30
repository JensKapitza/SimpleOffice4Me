# Interne Wirtschaftlichkeit je Los oder Verwertungsweg

Der Baustein rechnet mit bestätigten Buchungssnapshots und getrennten Szenarien;
er bucht selbst nichts und liefert keine Kundendaten. Beträge sind EUR-Cent
(netto, ohne Umsatzsteuer); keine Fremdwährungsumrechnung. Das aufrufende
Modul muss die Berechtigung und genaue Auswahl nach Los, Partner, Zeitraum
oder Verwertungsweg vorab durchsetzen und Mehrfachzuordnungen auflösen.

* **Historie:** Nettoerlöse abzüglich Gutschriften, direkte Kosten, zugeordnete
  Einkaufskosten, Gemeinkosten und gebuchte Arbeitszeit separat ausweisen.
  Arbeitszeit = gebuchte Minuten × zum Buchungszeitpunkt erfasster interner
  Satz, einmal pro Buchung kaufmännisch auf Cent gerundet. Derselbe Satz wird
  nicht nachträglich aus aktuellen Personalstammdaten nachgeladen.
* **Unvollständig:** Fehlender Wert ist nicht 0. Der bekannte Zwischensaldo ist
  sichtbar, aber eine endgültige Marge gibt es erst bei vollständigen Quellen.
  Buchungs-IDs müssen eindeutig sein, um Doppelzählung zu vermeiden.
* **Plan B:** Ausdrücklich geschätzte künftige Nettoerlöse und vermeidbare
  Kosten der Optionen vergleichen. Gleiche bereits angefallene Kosten werden
  offen ausgewiesen, aber nicht von den Zukunftsbeiträgen abgezogen. Sind
  Inputs offen, entsteht keine Differenz als Entscheidungshilfe.
* **Noch nicht angebunden:** persistente Kosten-/Zeitzuordnung, Rechnungen,
  Kundensichten, aggregierte Filter und Rollen im Frontend. Keine tatsächliche
  Zahlung, Steuerbuchung, Rechnung oder automatische Empfehlung.

Lokal ohne Dienste prüfen:

```sh
python -m unittest discover -s tests -p test_lot_economics.py -v
python -m py_compile app/lot_economics.py tests/test_lot_economics.py
```

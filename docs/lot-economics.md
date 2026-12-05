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


## Plan B in der Oberfläche

Admins öffnen **Werkzeuge & Dienste → Bibliothek → Lager und Verwertung → Verwertungswege vergleichen**. Die beiden Wege vergleichen erwartete Nettoerlöse abzüglich Erstattungen, zusätzlicher Kosten und interner Arbeit. Eine leere Angabe bleibt unbekannt; 0 gilt ausdrücklich als null. Bei 0 Minuten ist kein Kostensatz erforderlich. Gemeinsame, bereits angefallene Kosten werden nur separat angezeigt. Die Eingaben bleiben ausschließlich in der aktuellen Formularantwort und werden nicht als Buchungen oder Szenarien gespeichert. Der Plan-B-Vergleich ist keine historische Losmarge und liest noch keine Rechnungen oder Zeiterfassung aus.

Stehen die Beträge, der Kostensatz für den bisherigen Weg und die Annahmen für Plan B fest, muss die Restarbeitszeit nicht vorab geraten werden. Die Vorschau zeigt die letzte ganze Minute, bis zu der der bisherige Weg mindestens so wirtschaftlich ist wie Plan B. Der Kostensatz und die Plan-B-Annahmen bleiben dafür unverändert. Ein leerer Kostensatz ist bei ausdrücklich 0 eingegebenen Minuten für deren Rechnung entbehrlich, gilt aber nicht für weitere Arbeit als 0 €/h. Ein ausdrücklich eingegebener Nullsatz macht das Ergebnis dagegen unabhängig von zusätzlicher Zeit. Beim Verwertervergleich öffnet der Link nur das leere Plan-B-Formular; er überträgt keine historischen Beträge.


```sh
python -m unittest -v tests.test_lot_economics tests.test_lot_economics_http
```

## Interne Arbeitszeit-Evidenz

Die interne Schnittstelle `LotLabor` verwendet bestätigte Aufgabeneinträge aus dem bestehenden `TodoStore`, keine Anwesenheitsdauer und keine abgerechneten Gruppenminuten. Der eingegebene interne Satz wird bei der Zuordnung als solcher festgehalten; er gilt nicht als Nachweis eines historisch konfigurierten Tarifs. Ein Zeiteintrag kann in dieser ersten Ausbaustufe höchstens einem Los zugeordnet werden. Quellenänderungen behalten den ursprünglichen Wert bis zur bestätigten Korrektur mit dem ursprünglichen Satz; ohne zugängliche Quelle bleibt die Position offen. Kein Eintrag wird in der Zeiterfassung oder im Rechnungswesen verändert. Admins öffnen unter Projekte → Aufgaben eine vorhandene Zeitbuchung und wählen **Los zuordnen**. Unter **Ältere Zeitbuchungen einem Los zuordnen** sind aufgabenspezifisch auch Einträge jenseits der drei Kurzlinks verfügbar. Die Auswahl ist seitenweise, zeigt nur Datum und Dauer und übernimmt keine Notizen. Nach Auswahl des Inventarobjekts und Eingabe des internen Satzes folgt eine getrennte, fünf Minuten gültige Vorschau. Die Zuordnung schreibt ausschließlich den internen Nachweis. Über Bibliothek → Verwertungswege vergleichen → Zugeordnete Projektzeit lässt sich der Verlauf lesen; bei einer korrigierten Dauer ist eine eigene Vorschau und Bestätigung nötig. Fehlende Quellen werden nicht als 0 € angezeigt.

## Wirtschaftliche Nachweise

Im Zeitverlauf eines ausgewählten Inventarobjekts verlinkt **Wirtschaftliche Nachweise ansehen** auf direkte, eingefrorene EUR-Rechnungspositionen. Es gelten weiterhin Kontakt-Verwaltungsrechte. Die Position muss dieselbe Objekt-ID tragen und im Rechnungs-Snapshot mit geprüftem SHA-256 enthalten sein. Der Netto-Rechnungsbetrag ist kein Zahlungseingang. Dokumentweite Gutschriften und Ausbuchungen werden nicht frei auf Positionen verteilt; die endgültige Marge bleibt offen. Keine Vererbung aus dem Chargenbaum, keine Umrechnung fremder Währungen, keine Buchung oder Veränderung von Belegen.

Die Teilrechnung erscheint nur, wenn beide Quellen vorliegen: sichtbarer Netto-Rechnungsbetrag vor Korrekturen minus zuletzt bestätigter interner Zeitaufwand. Fehlender Zeitnachweis oder fehlende Kosten sind keine Nullbuchungen. Ist die Zeitquelle nachträglich geändert, bleibt der zuletzt bestätigte Wert bis zur Freigabe sichtbar; unzugängliche Zeitquellen werden nicht eingerechnet. Die Teilrechnung ist weder die historische Marge noch ein Zahlungseingang.


### Zugeordnete Einkaufs- und Verwertungsbelege

Im Losbericht wählen berechtigte Admins einen bereits mit dem Inventarobjekt verknüpften, zugänglichen Dokumentbeleg. Sie übernehmen den vollständigen Nettobetrag für genau dieses Los manuell als Einkauf oder externe Verwertung/Bearbeitung und bestätigen eine getrennte Vorschau. Die gleiche Dokument-ID wird systemweit höchstens einmal zugeordnet. Abgelöste, nicht mehr zugängliche oder geänderte Dateien werden nicht gerechnet und ihre Angaben bleiben verborgen. Die separate Kostensumme enthält nur verfügbare Nachweise. Sammelbelege, Aufteilungen, Belegwechsel und automatischer Einzug sind nicht Bestandteil dieser Ansicht. Es wird keine Zahlung oder Buchhaltungstransaktion erzeugt; historische Marge bleibt offen.

Betrag oder Kostenart eines zugänglichen, unveränderten Belegs können unter **Bestehende Zuordnung korrigieren** berichtigt werden. Die Vorschau zeigt beide Werte. Der alte Eintrag bleibt in der Historie erhalten; nur die jüngste bestätigte Angabe zählt. Eine überholte Vorschau wird abgewiesen. Beleg oder Los werden dadurch nicht ausgetauscht.

Der belegte Zwischensaldo erscheint, wenn mindestens ein sichtbarer Netto-Rechnungsnachweis, bestätigter Zeitnachweis und bestätigter Sachkostenbeleg vorliegen. Er zieht nur die bestätigten Einkaufs- und Verwertungskosten ab. Fehlende Kosten werden als fehlend angezeigt, nicht als 0. Der Saldo ist weder eine abgeschlossene historische Marge noch ein Zahlungseingang.


### Rechnungsempfänger im Vergleich

Im Belegvergleich zweier Inventarobjekte zeigt **Netto fakturiert je
Rechnungsempfänger** nur geprüfte Positionen aus eingefrorenen Rechnungen,
getrennt nach Kontakt-ID und Name zum Rechnungszeitpunkt. Gleichnamige Kontakte
oder geänderte Rechnungsnamen werden nicht vermischt. Eine leere Beleglage
bleibt „Offen“; eine nachgewiesene Null darf dagegen mit 0,00 € erscheinen.
Es wird über die Objekte hinweg nicht addiert. Das betrifft weder
Verwerterabrechnungen noch Zahlungseingänge oder Gewinnmargen.

Der optionale Empfängerfilter durchsucht den historischen Rechnungsnamen
oder die vollständige Kontakt-ID. Er wirkt vor der Anzeigegrenze von 50
Zeilen, nur auf sichtbare, geprüfte Empfänger und nicht auf die
Netto-Rechnungsbeträge je Objekt. Ein leerer Filter stellt die Liste wieder her.

Optional lässt sich die Empfängerliste nach dem **Rechnungsdatum** eingrenzen.
Die Grenzen gelten inklusive; eine leere Grenze bleibt offen. Maßgeblich ist
das Datum der geprüften, eingefrorenen Rechnung, nicht Zahlung oder Buchung.
Der Zeitraum wirkt gemeinsam mit dem Empfängerfilter und ändert weder die
Objekt-Gesamtsicht noch interne Kosten oder Verwertererlöse.

### Mehrere Verwerterbesuche desselben Loses

Wird ein Los zurückgenommen und später wieder abgegeben, bleiben beide
Übergaben in **Wirtschaftliche Nachweise** getrennt. Beim Prüfen eines neuen
Verwertungskosten- oder Erlösbelegs kann ein berechtigter Admin die passende
Übergabe auswählen. Die Vorschau zeigt Verwerter und Zeitpunkt. Der Beleg
zählt weiterhin einmal in der Los-Summe und, wenn ausdrücklich zugeordnet,
in genau einer Besuchszeile. Einem Los zugeordnete Belege ohne Übergabe
werden nicht auf Besuche verteilt. Betragskorrekturen behalten die ursprüngliche
Zuordnung; abgelöste oder geänderte Dokumente bleiben ausgeschlossen.

Die Besuchszeilen zeigen belegte Nettokosten, Nettoerlöse und internen Aufwand
separat. Zum Aufwand eine bestehende Projektzeit öffnen, **Arbeitszeit einem
einzelnen Verwerterbesuch zuordnen** wählen, Objekt und Übergabe auswählen und
den internen Kostensatz in der Vorschau prüfen. Derselbe Zeiteintrag kann
nicht erneut oder einer anderen Übergabe zugeordnet werden. Eine bestätigte
Dauerkorrektur behält Übergabe und Satz. Eine nicht zugeordnete Zeit bleibt
nur in der Los-Summe; eine inzwischen geänderte oder nicht lesbare Quelle
zählt für den Besuch erst nach entsprechender Bestätigung.

Der belegte Zwischensaldo je Besuch erscheint nur, wenn Erlös, Kosten und
interner Aufwand für diese Übergabe bestätigt und zugänglich sind.
Er ist weder eine vollständige Marge noch ein Zahlungseingang. Die Tabelle
ändert weder Lagerbestand, Projektzeit noch Übergabehistorie. Die gemeinsame Auswertung steht in der Verwerterübersicht.

**Verwerter über mehrere Lose vergleichen** gruppiert bestätigte Übergaben
nach der stabilen Kontakt-ID, nicht nach dem Namen. Im Formular genügt ein
Teil des Verwerternamens; gleichnamige Kontakte bleiben getrennt auswählbar.
Als Zeitraum gilt der
Tag der physischen Übergabe in UTC. Der Zeitraum darf höchstens 366 Tage und
100 sichtbare Übergaben umfassen; darüber fordert die Ansicht zum Eingrenzen
auf und zeigt keine abgeschnittenen Summen. Unvollständige Besuche bleiben
sichtbar. Die Summe pro Verwerter zeigt nur vollständig belegte Zwischensalden
und nennt deren Anzahl. Sie enthält weder nur dem Los zugeordnete Belege
noch Zahlungen oder Rechnungsumsätze. Eine Auswertung nach Warengruppe ist
noch getrennt zu ergänzen.

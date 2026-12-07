# Eingangsrechnungen, Kontoabgleich und Steuerberater-Pakete

1. **Dokumente → EÜR-Belege:** Eingangsrechnung oder Originalbeleg hochladen,
   Belegdatum, Lieferant und Betrag eingeben. Ein nicht bekanntes Zahlungsdatum
   bleibt leer. Die Datei wird mit ihrer SHA-256-Prüfsumme archiviert.
2. **Bankumsätze abgleichen:** Das eigene Konto auswählen und einen vorhandenen
   Umsatz öffnen. Vorschläge verwenden Richtung, Währung und verfügbare
   Restbeträge. Der Beleg wird erst nach Bestätigung mit dem selbst gewählten
   Teil- oder Gesamtbetrag verknüpft. Es wird weder eine Buchung erzeugt noch
   der Bankumsatz, das Original oder das Zahlungsdatum geändert. Bereits
   gebundene Beträge stehen nicht noch einmal zur Zuordnung bereit. Art,
   Zahlungsart und Brutto eines zugeordneten Belegs sind geschützt; andere
   Belegdaten lassen sich gemäß dem normalen Prüfstatus weiter bearbeiten.
   Bei eigenen Bank- und Kartenbelegen zeigt die Liste, ob kein, ein teilweiser
   oder ein vollständiger Abgleich vorliegt. Der offene Zuordnungsbetrag ist
   kein Zahlungsstatus und ändert kein Zahlungsdatum.
3. **Zeitraum anzeigen:** Jahr und bei Bedarf entweder Monat oder Quartal
   auswählen. Die Auswahl nach Belegdatum oder nach erfasstem Zahlungsdatum
   wirkt gleichermaßen auf Liste, CSV, ZIP und Stapeldruck. Bei Zahlungsdatum
   werden Belege ohne erfasstes Datum nicht einbezogen.
   **Bankbuchungsdatum (bestätigt)** filtert dagegen einzelne eigene,
   bestätigte Zuordnungen nach Buchungsdatum, auch bei leerem Zahlungsdatum.
   Verteilen sich Zahlungen auf zwei Quartale, enthält jedes Paket nur seine
   Teilbeträge in `Kontoabgleich.csv`, aber jeweils das unveränderte Original
   genau einmal. „Kontoabgleich CSV“ enthält dieselben gefilterten Zuordnungen
   wie die CSV im ZIP. Die Beträge der Belegliste sind keine Periodensummen.
4. **Steuerberater-ZIP:** Das Paket enthält die Belegliste (CSV), die
   unveränderten Originale sowie eine gesonderte CSV mit bestätigten
   Zuordnungen zu eigenen Kontoumsätzen. Der Download bricht ab, wenn auch nur
   ein Original fehlt oder seine Prüfsumme nicht stimmt. Das Paket ist kein
   offizieller DATEV-Transfer und ersetzt keinen Buchungsabschluss.
5. **Stapel-PDF zum Drucken:** Ein getrennt erzeugtes, passives Druck-PDF
   enthält die Seiten der ausgewählten lesbaren PDFs (lokales Poppler) und
   JPEG-/PNG-Bilder. XRechnung 3.0 (UBL und CII, Standardprofil) erscheint
   als gekennzeichnete Lesefassung mit Rechnungsnummer, Datum, Parteien,
   Positionen und Summen aus dem XML. Die Lesefassung zeigt Kerndaten und
   prüft die Rechnung nicht technisch. Wenn ein Beleg nicht druckbar ist
   (z. B. andere XML-Profile, nicht darstellbare Zeichen oder EML), oder eine
   Grenze überschritten wird, wird kein unvollständiges Druck-PDF ausgegeben.
   Das ZIP behält das unveränderte XML-Original; die Lesefassung ersetzt es
   nicht. Feldzuordnung: [KoSIT XRechnung-Visualisierung](https://github.com/itplr-kosit/xrechnung-visualization).


**Umsatzsteuer aus XRechnung:** Beim ersten Upload einer XRechnung im
Standardprofil (UBL oder CII) kann **Netto und Umsatzsteuer aus der XRechnung
übernehmen** gewählt werden. Nummer, Datum, Geschäftspartner, Währung (EUR)
und Bruttobetrag müssen passen. SimpleOffice übernimmt die ausgewiesenen
Netto- und Steuerbeträge, ohne aus dem Brutto einen Steuersatz zu schätzen.
Im CSV bleibt bei XML-Übernahme der einzelne Steuersatz leer, und die Spalte
**USt.-Quelle** nennt XRechnung. Die vollständige Aufschlüsselung bleibt im
XML-Original. Ein nachträglich zugeordnetes XML ändert keine schon erfassten
Beträge. Dies ist eine Übernahme von Angaben, keine steuerliche Prüfung.

**Erneuter Upload:** Identische Originalbytes zum selben Benutzer öffnen den
bereits erfassten Beleg. Umbenennen, ein anderes Datum oder abweichende
Beträge beim Versuch ersetzen keine vorhandenen Angaben oder Zuordnungen.
PDF und separate XML-Datei werden nicht automatisch zusammengeführt. Statt
beide als Ausgabe zu erfassen, beim bereits erfassten Beleg **Weitere
Originaldatei hinzufügen** öffnen und das passende PDF oder die XRechnung im
Standardprofil wählen. Die XML-Daten (Nummer, Belegdatum, Geschäftspartner,
Währung und Bruttobetrag) müssen zum gespeicherten Beleg passen und bleiben
danach geschützt. PDF und XML brauchen je eine eigene unveränderte Datei;
das ZIP archiviert beide und listet sie mit Beleg-ID und SHA-256 in
`Belegdateien.csv`. Kontoabgleich und Belegliste behalten einen Eintrag. Der
Stapel-Ausdruck verwendet für dieses Paar nur das PDF. Pro Paar sind höchstens
16 MiB pro Datei und 2 MiB für die XML vorgesehen. Die Zuordnung ersetzt
keine technische oder steuerliche Rechnungsprüfung.

Das ZIP ist auf 500 Originale beziehungsweise 128 MiB unverpackte
Originaldateien begrenzt. Der Stapeldruck ist auf 100 Seiten und 16 MiB pro
Original begrenzt (XRechnung-XML: maximal 2 MiB und 500 Positionen).
Bei größeren Vorgängen einen kürzeren Zeitraum auswählen.
Die Rechteprüfung erfolgt für jeden Export neu; Bestätigungen sind
kontogebunden und werden nicht für andere Benutzer exportiert. Es wird nichts
automatisch an den Steuerberater übertragen.

## Prüfung im Entwicklungsstand

Die PR-Matrix führt `tests.test_eur_receipts`, `tests.test_finance_matching_http`
und `tests.test_eur_period_workflow` aus. Die Tests verwenden ausschließlich
synthetische Originale und lokal eingespielte Umsätze. Sie decken Monats- und
Quartalsgrenzen, Rechteentzug, nicht vertrauenswürdige Zeitparameter,
Prüfsummenabweichungen, bestätigte Teilzahlungen und parallele Zuordnungen ab.
Die verpflichtenden Linux-PR-Jobs installieren Poppler bei Bedarf und prüfen
auch das echte Rendern und das Abbrechen bei einem beschädigten Original.
Ein weiterer Test schließt einen begonnenen ZIP- und PDF-Download und prüft,
dass beide temporären Streams freigegeben werden. Lokale Läufe ohne Poppler
können die Drucktests überspringen.

### Steuerbeträge bei einem vorhandenen Beleg prüfen

Bei einem offenen, bisher manuell erfassten Beleg mit XRechnung öffnet
**XML-Steuer prüfen** den Vergleich von Netto, Umsatzsteuer und Brutto.
Erst **Diese Steuerbeträge übernehmen** ersetzt die manuell berechneten
Netto- und Steuerwerte. Systemseitig werden der archivierte Datei-Hash,
Belegidentität, Währung und Summen erneut geprüft. Bei inzwischen
geänderten oder geprüften Belegen wird nichts geschrieben. Originale,
Bruttobetrag und bestätigte Kontozuordnungen werden nicht verändert.

### Internes ZIP nur für einen Beleg

**Internes Beleg-ZIP** in der Belegzeile enthält ausschließlich diesen
Beleg: die unveränderten Originale, eine einzelne Belegzeile, die
Datei-Prüfsummen und bestätigte Kontozuordnungen zu diesem Beleg. Für die
Einzelausgabe zählen auch Teilzahlungen aus anderen Monaten oder Quartalen.
Andere Belege, unbestätigte Zuordnungen und Kontodaten wie IBAN oder
Kontostand bleiben draußen. Das ZIP ist für die interne Ablage, nicht für
den Kundenversand. Die Monats-/Quartalspakete bleiben separat.

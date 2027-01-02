# Fakturama-Rechnungen vor der Migration prüfen

Unter **Einstellungen → Integrationen & Dienste → Datenmigration** können
Administratoren einen vorbereiteten Fakturama-Rechnungsexport prüfen. Dort
steht eine leere CSV-Vorlage zum Download bereit. Die Vorschau zeigt die
Zuordnung der Quelldaten, Beträge und historischen Rechnungsadressen.
Der Upload und die Vorschau werden nicht in der Geschäftsablage gespeichert.
Im Audit stehen der technische Vorgang und sein Ergebnis.

## Quelle und Vorbereitung

Dieses Profil ist eine CSV-Projektion für SimpleOffice, Version 1. Es basiert
auf den Rechnungstabellen und Empfängerfeldern aus der Analyse des lokalen
Fakturama-2.2-Quellstands `768b78e6`. Die Analyse belegt die Felder und
Beziehungen. Das unterstützte CSV-Layout ist unten definiert. Native CSV-,
ODS- und Datenbanksicherungen benötigen eine vorherige Übertragung in dieses
Layout. Der Testbestand wurde synthetisch erstellt.

1. Eine lesbare Kopie des Fakturama-Bestands verwenden. In der installierten
   Version die Rechnungen aus dem Modell `Invoice` und dem zugehörigen
   Datensatz `Document` ermitteln. Die Quellanalyse benennt `FKT_INVOICE` und
   `FKT_DOCUMENT` als Tabellen für diese beiden Modelle.
2. Für jede Rechnung genau einen historischen Rechnungsempfänger aus
   `Document.receiver` beziehungsweise `FKT_DOCUMENTRECEIVER` in die Vorlage
   übertragen. Die Adressrolle in den Quelldaten prüfen. Aktuelle Anschriften
   aus dem Kontaktstamm dürfen einen historischen Empfänger nicht ersetzen.
3. Die IDs der Quellobjekte unverändert als Text übernehmen. Bei Zahlwerten
   Punkt oder Komma als Dezimaltrennzeichen verwenden und Tausendertrennzeichen
   entfernen. Für die Belegwährung den im Quellbestand dokumentierten
   dreistelligen Code eintragen, auch wenn die Währung für alle Zeilen gilt.
4. Die CSV als UTF-8 mit Semikolon speichern und hochladen. Ein optionales
   UTF-8-BOM wird erkannt. Die Datei darf bis zu 200 Belegzeilen und 256 KiB
   enthalten.

## Profil und Feldzuordnung

Die erste Zeile der heruntergeladenen Vorlage enthält das Profil. Ab der
zweiten Zeile folgen die Spaltenüberschriften und danach die Datenzeilen.

```csv
simpleoffice-fakturama-invoices;1;2.2.0
document_id;document_number;document_date;currency;total_value;receiver_id;buyer_name;buyer_street;buyer_postal_code;buyer_city;buyer_country;origin_contact_id;origin_address_id;source_document_id;invoice_reference_id;paid_value
```

| CSV-Spalten | Quelle und Bedeutung |
|---|---|
| `document_id`, `document_number`, `document_date` | ID des Rechnungsdatensatzes, ursprüngliche Belegnummer und `Document.documentDate` als `YYYY-MM-DD` |
| `currency`, `total_value`, `paid_value` | Quellwährung, `Document.totalValue` und optional `Document.paidValue`. Die Vorschau übernimmt die Beträge als `Decimal` mit maximal zwölf Stellen vor und vier nach dem Trennzeichen. Sie berechnet keine neuen Summen. |
| `receiver_id`, `buyer_name` | ID des `DocumentReceiver` und der als Rechnungsempfänger ausgewiesene Name aus dessen Snapshot, gegebenenfalls aus Firma und Namensfeldern zusammengesetzt |
| `buyer_street`, `buyer_postal_code`, `buyer_city`, `buyer_country` | `street`, `zip`, `city`, `countryCode` des historischen Empfängers. Land und Währung verwenden zweistellige bzw. dreistellige Codes in Großbuchstaben. Die Vorschau prüft deren Schreibweise. |
| `origin_contact_id`, `origin_address_id` | Optionale `DocumentReceiver.originContactId` und `originAddressId`, getrennt von der Snapshot-ID |
| `source_document_id`, `invoice_reference_id` | Optionale Quell-IDs aus `Document.sourceDocument` und `Document.invoiceReference`. Beide bleiben getrennt. Die Vorschau löst Verweise nicht auf. |

Die Spaltenreihenfolge ist frei. Zusätzliche Spaltennamen dürfen bis zu 64
ASCII-Zeichen aus Kleinbuchstaben, Ziffern und Unterstrichen enthalten und
beginnen mit einem Kleinbuchstaben. Insgesamt sind höchstens 40 Spalten und
240 Zeichen pro Feld vorgesehen. Fehlende Pflichtwerte und befüllte
unbekannte Spalten erscheinen als **Zuordnung offen**. Doppelte Dokument-IDs
aus lesbaren Zeilen werden pro Datei als **Abgelehnt** markiert.
Ungültige Datums- oder Zahlenwerte und Zeilen mit abweichender Spaltenzahl
werden ebenfalls abgelehnt. Syntaktisch ungültige Dateien und andere
Profilversionen werden als Ganzes zurückgewiesen. **Erkannt** bedeutet, dass
die Zeile alle für diese Vorschau vorgesehenen Felder zuordnen konnte.

Der Beispieldatensatz enthält je eine erkannte, eine unvollständige und eine
ungültige Zeile. [Synthetische CSV-Datei](../tests/fixtures/fakturama/invoices-v1.csv)

## Bestands-JSON, Projektion v1 (lesende Erweiterung)

Auf derselben Administrationsseite kann alternativ ein vorbereitetes
**Bestands-JSON** geprüft werden. Der Download liefert ein leeres Profil
`simpleoffice-fakturama-inventory`, Version `1`, Quellversion `2.2.0`.
Es handelt sich wie beim alten CSV um eine SimpleOffice-Projektion, **nicht**
um das native Fakturama-Schema. Die bisherige CSV bleibt unverändert.
Ein vollständiges synthetisches Beispiel ist
[inventory-v1.json](../tests/fixtures/fakturama/inventory-v1.json).

### Projektion und Vollständigkeit

- `sections` enthält jede unten genannte Entitätenliste. Eine fehlende Liste
  ist ein offener Bereich; eine leere Liste ist eine explizite Angabe des
  Exporteurs und kein unabhängig geprüfter Beweis, dass die Quelle leer war.
- Jede Zeile enthält eine unveränderte `source_id` als Text (führende Nullen
  behalten). Die weiteren Felder sind Text oder JSON-`null`; fehlend,
  leerer Text und null bleiben unterscheidbar. Mehrzeiliger Text ist zulässig.
  Datumsfelder verwenden YYYY-MM-DD, Geld/Mengen Dezimaltext ohne Exponent.
- `source_counts` enthält unabhängig aus der Quelle ermittelte Anzahlen
  für alle Bereiche, einschließlich null Datensätzen. `source_totals`
  enthält je Währung die unabhängig ermittelten Dokumentwerte
  `currency`, `count`, `total_value`, `paid_count`, `paid_value`.
  Unbekannte Zahlbeträge zählen nicht zum `paid_count`.
  Die Vorschau berechnet diese Kontrollwerte aus den eindeutig erkannten
  Belegzeilen; sie summiert auch negative Korrekturen und trennt Währungen.
  Das ist ein Bestandsabgleich, keine Aussage über Umsatz, Steuer oder
  offene Forderungen. Unvollständige/ungültige Belege werden ausgeschlossen
  und gezählt. Positions-, Steuer- und Zahlungsberechnungen sind nicht neu
  interpretiert; keine stille Rundung oder Umrechnung.
- Die Quell-IDs müssen je Bereich eindeutig sein. Verweise werden getrennt
  aufgelöst, z. B. Ursprungsbeleg und Rechnungsreferenz, Kontakt-/Adressstamm
  und historischer Empfänger. Für Geschäftsdokumente außer Briefen ist ein
  expliziter Empfänger-Snapshot mit Rolle `billing` vorgesehen.
  Nichtleere Standard-IDs in Einstellungen (`default_vat_id`,
  `default_payment_id`, `default_shipping_id`) müssen auf genau einen
  eindeutig erkannten Steuer-, Zahlungs- bzw. Versanddatensatz verweisen.
  Fehlende, mehrdeutige oder nicht erkannte Ziele blockieren die Vorschau;
  nicht gesetzte Standardwerte bleiben fehlend, leer oder null.
- Belegtypen: `offer`, `order`, `order_confirmation`, `delivery_note`,
  `invoice`, `correction`, `reminder`, `proforma`, `letter`.
  Statusprojektion: draft, open, processing, sent, finalized, unpaid,
  partial, paid, overdue, cancelled, corrected, written_off. Neue oder
  nicht sicher zuordenbare Quelltypen/-status nicht raten.
- Originale sind ausschließlich Metadaten: `files` mit logischer ID,
  Typ, relativem Namen, SHA-256 und deklarierter Verfügbarkeit
  (`declared_present` oder fehlend). Nicht als tatsächlich vorhanden oder
  verifiziert ausgeben. Die Vorschau löst keine Pfade auf, liest keine
  fremden Dateien und führt keine Vorlagen/Makros aus.
- Eine vorbereitete Projektion ist auf 256 KiB, 1000 Zeilen insgesamt,
  100 Felder pro Datensatz und 4096 Zeichen pro Textwert begrenzt.
  Unbekannte Profil-/Quellversionen, verschachtelte Daten, doppelte
  JSON-Schlüssel, ungültiges UTF-8/JSON und übergroße Eingaben werden
  kontrolliert abgewiesen. Größere reale Bestände brauchen eine gesondert
  geprüfte Erweiterung; Bestandskontrollen dürfen nicht durch unvollständiges
  Aufteilen fingiert werden.

### Feldmatrix und geplante Zielbereiche

Die vollständige Feld-Allowlist steht in
[SCHEMAS und REFERENCES](../app/fakturama_manifest.py). Sie umfasst die in
der Quellanalyse beschriebenen Felder als eigene, flache Projektionsnamen.
Nicht-primitive Quelldaten (z. B. Staffelpreise, Attribute) müssen vom
Exporteur zunächst nachvollziehbar projiziert werden; komplexe Werte sind
nicht automatisch gemappt. Unbekannte Felder werden namentlich gemeldet,
ihre Inhalte nicht als bekannte Zielwerte angezeigt.

| Bereich | Fakturama-Objekte / Quellbeziehung | Zielbereich (noch zu prüfen) |
| --- | --- | --- |
| contacts, addresses | Contact, Address; customerNumber, supplierNumber, payment, contactTypes, Notizen | bestehendes ContactStore/CRM |
| products | Product, Preise, Einheit, VAT, Staffelpreise, Notizen | ObjectStore/Leistungskatalog |
| taxes, payments, shipping | VAT, Payment, Shipping; Rabatt/Skonto, Texte, autoVat vs shippingVat | bestehende Rechnungs-/Firmenprofile |
| documents, receivers, positions | Document, DocumentReceiver, DocumentItem; sourceDocument vs invoiceReference, originContactId/originAddressId, posNr, itemVat | vorhandene Business-Dokumente, Finance-Lifecycle, Rechnungssnapshots |
| vouchers, voucher_positions | Voucher, VoucherItem; getrennte Beleg-/Dokumentnummer | Finanzbelege |
| templates, files | Druckvorlagen und referenzierte Originale (nur Manifest) | vorhandene Vorlagen und DMS |
| settings, number_ranges, text_blocks | Firmen-/Dokumentpräferenzen, getrennte Nummernkreise, Textbausteine | bestehende Einstellungen, Nummernkreise, Template-Tokens |

Einstellungen nur über ausgewählte nicht geheime Schlüssel projizieren;
Zugangsdaten/Passwörter gehören grundsätzlich nicht in das Manifest.
Die Quellversion, das tatsächliche native Schema und die Semantik eines
vollständigen realen Bestands müssen vor einem späteren Import separat
bestätigt werden. Die Vorschau speichert keine Geschäftsdatensätze und
erlaubt keinen Import. Native HSQLDB/MariaDB-/ODS-Exporte, tatsächliche
Datei-Hashes, vollständige Steuer-/Positionssummen und reales Volumen sind
noch nicht nachgewiesen. Siehe #1968 und #1976.

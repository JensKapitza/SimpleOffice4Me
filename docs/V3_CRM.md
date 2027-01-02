# CRM 3.0

CRM 3.0 adds relationship history and a joined working view without replacing ContactStore, CardDAV, projects, tasks, calendar or invoices.

## Relationship model

The implementation uses the V3 RelationStore with one undirected crm_link per endpoint pair. Direction and history live in bounded role records inside the relation metadata. This allows the same person/company pair to carry several roles and several historical periods without changing the generic relation schema.

Supported role keys are:

- works_at
- contact_for
- customer
- supplier
- employee
- parent_company
- subsidiary
- custom with a required human label

Each role can hold status (planned, active, former), start/end date, function/title and a short note. Ending a role never deletes it.

## Existing company links

Existing company_contact_id and company-name fields remain authoritative for CardDAV/vCard compatibility. The V3 workspace displays that existing assignment but does not silently rewrite it on GET.

## Merge safety

Before ContactManagement removes a duplicate contact, CRM role records are copied to the selected target and deduplicated by stable role_id. Only after the contact write succeeds are obsolete crm_link rows for the old contact cleaned up. If cleanup fails, the target copy already contains the relationship data and the stale source row can be repaired later.

## Workspace providers

The CRM workspace reads data from existing stores:

- ContactStore for contact/company identity and visible company people;
- RelationStore for historical CRM roles;
- ProjectStore only when the existing projects feature is granted;
- TodoStore using its existing contact filter;
- CalendarStore using its existing actor visibility;
- DocumentStore plus document_visible for linked documents;
- invoices only for a contact the actor may manage;
- legacy CRM activities/history by reference to the existing ContactCRMStore.

No provider copies its source records into CRM storage.

## Rollout

The UI and routes require SIMPLEOFFICE_V3_CRM_ENABLED=true. With the capability off, existing CRM, ContactStore, CardDAV and vCard paths are unchanged.

## Private kaufmännische Ergänzungen (Fakturama-Abgleich)

Im vorhandenen Kontakt → CRM → **Stammdaten und Konditionen** werden
zusätzlich die Anrede, der Namenszusatz, die Registernummer, eine
Bonitätsangabe (freier Text), GLN, Webshop-Benutzername und die bevorzugte
Preisbasis (nicht angegeben/netto/brutto) gepflegt. Es entsteht kein neuer
Kontaktstamm. Das vorhandene `ContactCRMStore`-Sidecar speichert diese
Angaben an der stabilen Kontakt-ID, nicht an Name oder Firma.

- Fehlende Felder in älteren Formularen/Store-Aufrufen lassen vorhandene
  Zusatzdaten unverändert; explizit leere Eingaben löschen den Wert.
  GLN bleibt Text einschließlich führender Nullen; die Prüfung als
  E-Rechnungskennung und eine automatische Preis-/Steuerbehandlung sind
  ausdrücklich nicht Bestandteil dieses Teilpakets.
- Nur Kontaktmanager können die Daten lesen und ändern. CardDAV, vCard,
  öffentliche Kontaktaktualisierung, CSV und Rechnungs-/Briefgenerierung
  werden nicht um diese Felder erweitert. Das allgemeine Revisionsereignis
  enthält keine neuen Rohwerte; die CRM-Änderungshistorie nennt die Felder.
  V3 gewährt Lesern ohne Bearbeitungsrecht keine CRM-Sidecar- oder
  CRM-Aktivitätsdaten.
- Das Zusammenführen eines Quellkontakts mit vorhandenen Zusatzdaten
  wird blockiert, ebenso das Erweitern des Managerkreises beim
  Zusammenführen mit einem Zielkontakt mit Zusatzdaten. Die vollständige
  Konfliktauflösung und Übertragung der CRM-Datensätze bleiben offen.
  Vor einem Merge müssen die Werte bewusst abgeglichen werden; sie werden
  nicht anhand des Namens kopiert. Beschädigte CRM-Dateien werden bei
  Änderungen nicht überschrieben. Doppelte JSON-Schlüssel (auch in
  einzelnen Datensätzen) gelten als beschädigte Daten; CRM-Schreibvorgänge
  und Kontaktzusammenführungen werden vor Änderungen abgebrochen.

### Feldmatrix für #1969

| Quellangabe | Bestehender Zielbereich / offene Arbeit |
| --- | --- |
| Kundennummer, Lieferantennummer, Rollen, Rabatt, Zahlungsbedingungen/-tage, Steuer-/USt-ID, Notiz | ContactCRMStore; keine Duplikate im neuen Feldsatz |
| Vor-/Nachname, Firma, Titel/Funktion, Geburtstag, Webseite, E-Mail, Telefon | ContactStore; Alias/Nickname semantisch anhand echter Quelle prüfen |
| Anrede, Namenszusatz, Registernummer, Bonität, Nettopreis-/Bruttopreispräferenz, GLN, Webshop-Benutzername | CRM-Zusatzdaten aus diesem Teilpaket; keine automatische Übernahme in Dokumente |
| Adressen und Kommunikation, Rechnungs-/Lieferrollen | bestehende ContactStore-/CRM-Adressmodelle; stabile CRM-Adress-ID, Ortsteil/Zusatz und adressbezogener Ansprechpartner/Kontaktkanäle noch abzugleichen |
| Historischer Belegempfänger | bestehender Rechnungs-Snapshot bleibt unverändert; Adressauswahl und vollständiger Ausgabe-/E-Rechnungsabgleich noch zu prüfen |

Die Zuordnung realer Fakturama-IDs und die Übernahme eines vollständigen
Quellbestands erfolgen erst im ausdrücklich bestätigten Migrationsablauf
(#1976); das vorliegende Teilpaket importiert keine Daten.

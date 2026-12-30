# Finanzdatenbank: Initialisierung und Updates

Der gemeinsame Finanzkern speichert Daten in
`.simpleoffice-meta/finance.sqlite3` unter dem Dokumentenverzeichnis.
`FinanceStore` initialisiert das Schema beim Öffnen mit `CREATE TABLE IF NOT EXISTS`.
Bestehende Konten, Buchungen und Audit-Einträge bleiben dabei erhalten.

Das Schema umfasst auch wiederkehrende Verpflichtungen (`finance_obligation`),
bestätigte Buchungszuordnungen (`finance_transaction_match`), Bankverbindungsmetadaten
(`finance_bank_connection`) und den Bearbeitungsstand je Steuerjahr (`finance_tax_year`).
Eindeutige Schlüssel sichern wiederholte Zuordnungen und Bankverbindungsregistrierungen
ab. Bankverbindungen enthalten keine PIN, TAN oder Passwörter; entsprechende Eingaben
werden vom Store abgewiesen.

Bei einem Update von einem Stand ohne diese vier Tabellen genügt der nächste reguläre
Zugriff auf den Finanzkern. Die SQLite-Datei nicht löschen oder manuell ersetzen.
Vor Updates die bestehenden Sicherungsverfahren für das Dokumentenverzeichnis verwenden.
Bei Schreib- oder Dateiberechtigungsfehlern müssen die Zugriffsrechte des ausführenden
SimpleOffice-Benutzers geprüft werden.

## Mehrere Auszüge in einer Datei

Eine CAMT-/MT940-Datei kann mehrere Auszugsabschnitte enthalten, auch für dasselbe
Konto. Der Original-Dateihash bleibt unverändert. Neue Import-Batches sind über
lokales Konto, SHA-256 und den ausdrücklich gewählten, nullbasierten
Auszugsindex eindeutig. Jeder Abschnitt wird separat bestätigt und kann ohne
erneutes Buchen wiederholt aufgerufen werden. Bankreferenz-Deduplizierung und die
Prüfhinweise für mögliche Dubletten bleiben wie bisher.

Die Migration ergänzt den Index im bestehenden Schema, ersetzt den vorherigen
Eindeutigkeitsschlüssel und belässt vorhandene Batches und Buchungs-IDs unverändert.
Altimporte haben den expliziten Index `-1` (unbekannt). Bei exakt derselben
Originaldatei darf ein alter Abschnitt nur dann als vorhanden gelten, wenn
Format, Zeitraum, Zeilenzahl und Konto einen eindeutigen Abschnitt ergeben. Bei
Mehrdeutigkeit wird nichts neu importiert; vorhandene Buchungen sind zuerst
manuell zu prüfen. Auch ein eindeutig zuordenbarer Altbatch belegt nur, dass
ein Importdatensatz vorhanden ist, nicht die Vollständigkeit seiner Buchungen.
Dafür gibt es einen getrennten Hinweis ohne behauptete Anzahl bereits
gespeicherter Zeilen. Eindeutige andere Abschnitte bleiben separat importierbar.
Es gibt keine automatische Nachbuchung oder Rückstufung auf
eine ältere Softwareversion. Vor dem Update die bestehende Datenbank sichern.

Batch, Buchungen und Audit-Einträge eines neu bestätigten Abschnitts werden in
einer SQLite-Transaktion gespeichert. Ein Fehler vor dem Abschluss rollt diesen
Abschnitt zurück. Bereits abgeschlossene andere Abschnitte bleiben erhalten;
nach einer Fehlermeldung bewusst erneut prüfen und auswählen. Historische
unvollständige Altimporte werden damit nicht automatisch repariert.

## Bankumsatz-Abgleich

Der Abgleich zeigt erklärbare, nicht bindende Vorschläge. Rechnungen erscheinen nur,
wenn der angemeldete Benutzer den verknüpften Kontakt verwalten darf. Beim Bestätigen
werden Vorschlag und Score serverseitig erneut berechnet; übermittelte Objekt-IDs oder
Scores allein reichen nicht aus. Eine Bestätigung legt nur eine auditiert gespeicherte
Zuordnung an und ändert weder den unveränderlichen Bankumsatz noch Rechnung, Vertrag oder
Beleg. Teilzuordnungen dürfen den Umsatzbetrag nicht überschreiten.

## FinTS-Kontostände und Umsatzabruf

Nach Konfiguration einer FinTS-Bankverbindung, dem Kontenabruf und der manuellen
Zuordnung eines Bankkontos zu einem lokalen Konto kann die Finance-Oberfläche einen
Kontostand ausdrücklich und nur lesend abrufen. Die PIN wird für den einzelnen
POST-Aufruf benötigt, nicht gespeichert und nicht in die Antwort aufgenommen. Die
Saldoantwort wird mit `no-store` ausgeliefert und nicht als Buchung persistiert. Der
gebuchte Saldo wird angezeigt; ein verfügbarer Saldo erscheint nur, wenn die Bank bzw.
die FinTS-Bibliothek ihn separat liefert.

Die optionale FinTS-Bibliothek wird über das Extra `banking` mit dem mitgelieferten,
verifizierten PyFinTS-Wheel installiert (siehe [Installation](FINTS_BANKING.md#installation-aus-dem-projekt-checkout)). python-fints
ab Version 4 verlangt eine bei der Deutschen Kreditwirtschaft registrierte Produkt-ID;
diese wird in der Administration unter FinTS hinterlegt (persistente Einstellung
`finance.fints_product_id`, keine Umgebungsvariable). Sie ist eine Produktkennung,
keine Benutzer-PIN oder TAN. Ohne gültige Produkt-ID starten FinTS-Abrufe nicht und
zeigen eine entsprechende Konfigurationsmeldung.

Beim ausdrücklich gestarteten Kontenabruf liest die Oberfläche zusätzlich die von
python-fints bereitgestellten Bank-/Kontofähigkeiten für Salden und Umsätze sowie die
unterstützten TAN-Verfahren aus. Angezeigt werden nur diese begrenzten Lesefähigkeiten
und TAN-Verfahrensnamen/-Kennungen mit Versions-/Prozessangaben. Pro-Konto-Fähigkeiten
werden nur mit der bereits für den Kontenabruf verwendeten Remote-Konto-ID verbunden;
Besitzernamen und rohe Konto-/Bankparameter werden nicht in das Fähigkeitsprofil übernommen.
Das Profil wird nicht persistiert.
Fehlende Angaben werden als „nicht ermittelt“ angezeigt und nicht als Unterstützung
ausgegeben. Meldet die Bank für ein Konto eine Leseoperation ausdrücklich als nicht
unterstützt, wird der Abruf vor dem entsprechenden Bibliotheksaufruf abgelehnt; die
gültige Bankverbindung bleibt für andere unterstützte Lesezugriffe nutzbar. Die
Fähigkeitsantwort ist `no-store`.

Fordert die Bank für einen ausdrücklich gestarteten Saldo- oder Umsatzabruf eine TAN oder
App-Freigabe, kann der einzelne lesende Vorgang fortgesetzt werden. Das umfasst auch eine
TAN-Herausforderung beim Abruf der Kontenliste. Der kurzlebige python-fints-Client-, Dialog-
und Retry-Zustand wird mit `SECRET_KEY` serverseitig verschlüsselt gespeichert und an den
angemeldeten Benutzer, die Bankverbindung und die aktuelle lokale/entfernte Kontozuordnung
gebunden. Transaktionsfreigaben binden außerdem den ursprünglichen Abrufzeitraum sowie die
bereits erfolgreich synchronisierten Konten, damit ein Resume keine Kontoänderung übernimmt
und diese Konten nicht erneut abruft. Der unveränderte Umsatzzeitraum ist auf höchstens 370
Tage begrenzt.

Herausforderungen verfallen nach fünf Minuten. Der decoupled App-Freigabemodus wird separat
im authentifizierten Payload gehalten, da python-fints ihn nicht im Retry-Blob serialisiert.
Der zufällige Fortsetzungstoken wird nur gehasht gespeichert und kann einmalig verwendet
werden. Je Benutzer sind höchstens drei und insgesamt höchstens 100 Freigaben offen. Der
Token wird ausschließlich als CSRF-geschütztes Formularfeld übertragen. Für die Fortsetzung
müssen PIN und gegebenenfalls TAN erneut eingegeben werden; beide bleiben request-lokal und
werden weder im Zustand noch in der Datenbank gespeichert. App-Freigaben übermitteln keine
TAN. Umsatzdaten werden erst nach vollständiger Rückgabe und Normalisierung für das jeweilige
Konto importiert; davor erfolgreich abgeschlossene Konten bleiben erhalten und werden beim
Resume übersprungen.

Neu gestartete, reine Kontoermittlungs-, Saldo- und Umsatz-Leseabrufe werden
bei einer von python-fints als vorübergehend gemeldeten
Transport-Verbindungsunterbrechung höchstens zweimal mit exponentiellem,
begrenztem Jitter wiederholt.
TLS-/Proxy-Fehler, Bank-Protokoll-/HTTP-Ablehnungen und fachliche Fehler werden nicht wiederholt.
Eine TAN-Fortsetzung wird wegen ihres kurzlebigen, einmaligen Dialogzustands nie
automatisch erneut gesendet. Die Buchungen werden erst nach vollständig
erfolgreichem Abruf importiert; vorhandene Idempotenzschlüssel schützen weiterhin
vor doppeltem Import.

Andere FinTS-Operationen bleiben fail-closed; insbesondere werden keine Zahlungsaufträge
ausgeführt. Deaktivierte Bankverbindungen dürfen keine Kontostands-, Kontoermittlungs- oder
Umsatzabrufe starten. Kontoauszüge können weiterhin manuell über CSV, CAMT oder MT940
importiert werden. Das additive Datenbankschema migriert bestehende SCA-Challenge-Zeilen beim
regulären Öffnen, ohne gespeicherte Challenges zu verwerfen.

Regressionstests für Neuinstallation, additive Aktualisierung, erneutes Öffnen,
Mandantentrennung und Wiederholbarkeit:

```sh
python -m unittest tests.test_finance_store
```

## Browsergestützter Santander-Export

Der Browser-Export ist als sichtbarer, nutzerinitiierter Ablauf konfiguriert. Die
Bankbrowser-Einstellung, Export-Timeout, Importlimit und Vorschau-Aufbewahrung werden
im Finance-Settings-Store gespeichert und revisionssicher auditiert. Das Timeout beträgt
standardmäßig 300 Sekunden und kann zwischen 30 und 1800 Sekunden eingestellt werden.
Das Importlimit beträgt standardmäßig 25 MiB; Administratoren können es auf 1 bis 25 MiB
begrenzen. 25 MiB bleibt zusätzlich die feste Parser-Obergrenze. Vorschauen werden nach
24 Stunden gelöscht; die Aufbewahrung ist zwischen 1 Stunde und 7 Tagen einstellbar und
wird auch beim Import-Commit geprüft. Änderungen gelten ohne Neustart. Ein Browser kann
nur lokal auf dem ausführenden Rechner gestartet werden; bei Serverbetrieb öffnet er sich
nicht auf einem entfernten Client. Die Einstellungen lassen sich revisionssicher auf ihre
Standardwerte zurücksetzen. Importformate bleiben auf CSV, CAMT.052/CAMT.053 und MT940
beschränkt.
Der Start-Endpunkt ist ausschließlich Administratoren zugänglich und nur bei
Loopback-Client und Loopback-Host erreichbar. Login und Bankfreigabe erfolgen in
einer sichtbaren, einmaligen Sitzung; Zugangsdaten und Cookies werden nicht
dauerhaft gespeichert.

Der Browser darf ausschließlich HTTPS-Navigationen und -Subrequests zu
`santander.de` und dessen Subdomains senden. Externe MFA-Webseiten und andere
Drittanbieterressourcen werden blockiert; die Freigabe muss in der Santander-App
oder auf dem Mobiltelefon erfolgen. Falls die Bank den Export oder die Freigabe
blockiert, bleibt der manuelle Dateiimport der vorgesehene Fallback.

Alle Browser-TCP-Verbindungen laufen zusätzlich durch einen kurzlebigen,
loopback-gebundenen CONNECT-Proxy. Der Proxy akzeptiert nur Port 443, löst den
Santander-Host innerhalb von fünf Sekunden auf, lehnt jede DNS-Antwort mit
nicht-öffentlichen Adressen ab und verbindet direkt mit einer geprüften
numerischen Adresse; so führt eine zweite DNS-Auflösung beim Verbindungsaufbau
nicht zu DNS-Rebinding.
TLS-Zertifikatsprüfung und Hostname/SNI-Prüfung verbleiben beim Browser und
werden nicht abgeschaltet. Pro Sitzung sind höchstens 16 gleichzeitige
Proxyverbindungen und 100 MiB aggregierter Proxyverkehr erlaubt. Pro Prozess
kann nur eine Banking-Browsersitzung gleichzeitig geöffnet sein; die Sitzung
bleibt zusätzlich durch das konfigurierte Browser-Timeout begrenzt.
Der Download wird vor der Vorschau validiert und erst danach im benutzergebundenen
Staging abgelegt; abgelehnte Exporte hinterlassen keine Importvorschau.

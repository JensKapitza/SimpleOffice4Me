# SimpleOffice4Me

<img src="docs/assets/simpleoffice-documentation-logo.png" width="180" alt="SimpleOffice4Me: weißer Dokumentordner auf Petrol mit goldenen Verbindungen">

## Orientierung für Version 3.0

Die 3.0-Erweiterungen bauen auf dem bestehenden V2/Post-V2-System auf. Ihre
16 registrierten Capabilities sind standardmäßig deaktiviert. Die Paketversion
ist auf **3.0.0** angehoben. Am 16.11.2026 hat der Projekteigentümer
[#505 und #506 zur Schließung freigegeben](docs/V3_RELEASE_GATE.md#closure-decision-for-505506--2026-11-16).
Für die verbliebenen Praxistests gilt die dort dokumentierte Abnahmeentscheidung.

- [Dokumentationsübersicht mit vollständigem Markdown-Dateiregister](docs/README.md)
- [Funktionsabgleich und nächste Umsetzungspakete](docs/FUNKTIONSABGLEICH.md)
- [Tauri-2-Client für bestehende HTTPS-Server](desktop/tauri/README.md)
- [3.0-Betrieb: Funktionen, Schalter, Freigaben und Rückkehr](docs/V3_BETRIEBSLEITFADEN.md)
- [Konfigurationsregister mit Quellen und Sicherheitsgrenzen](docs/KONFIGURATIONSREGISTER.md)
- [Dokumentations- und Issue-Prüfung samt bekannten Abweichungen](docs/DOKUMENTATIONSPRUEFUNG_3_0.md)
- [Öffentliche, rein lesende Repository-Arbeitszentrale](docs/REPOSITORY_ARBEITSZENTRALE.md)

Das [Dokumentationslogo](docs/assets/README.md) greift die vorhandene
Ordner-/Petrol-Marke auf. „2080“ ist seine gestalterische Zukunftsidee;
Prüfdaten und Release-Aussagen beziehen sich auf den tatsächlichen Stand.

SimpleOffice4Me ist eine selbst betriebene Office-, Dokumenten- und
CRM-Anwendung auf Basis von Python und Flask. Sie bündelt Dokumente, Kontakte,
Kalender, Rechnungen und sichere Dateiübertragungen in einer Oberfläche.

Unter **`/repository-workspace/`** ist die Arbeitszentrale für dieses Repository
ohne Office-Konto erreichbar, auch über die Anmeldeseite und **Mehr →
Arbeitszentrale**. Sie bündelt PRs, Issues, CI-, Review- und berechtigte
Security-Funde mit Filtern, Prüfschritten und lokalen Arbeitsaufträgen.
**Daten aktualisieren** liest Quellen erneut; die Ansicht führt keine Merges,
Schließungen, Zuweisungen, CI-Neustarts oder Softwareupdates aus. Optional lässt
sich eine GitHub App mit Leseberechtigungen für die Device-Anmeldung
[konfigurieren](docs/REPOSITORY_ARBEITSZENTRALE.md#optionale-github-anmeldung).

## Büroengel / ContextFlow (Hackathon, Meta-only)

Der Büroengel bereitet reale Büroabläufe als prüffähige Entwürfe mit Quellen
vor (Foto-Befunde, Kontakt- und Objektvorschläge, Aufgaben mit Freigabe):
Menschen prüfen und übernehmen ausdrücklich – keine automatische Buchung,
keine automatische Mail, keine Geld- oder Außenaktion ohne Freigabe.

Die Wettbewerbsfassung, wie im [ContextFlow-Hackathon-README](docs/hackathon/contextflow/README.md) dokumentiert, läuft
ausschließlich mit Meta-Modellen: Cloud-Pin exakt
`muse-spark-1.3-contributor` über die Meta Model API (nur synthetische
Demo-Daten, nur mit Einwilligung); lokal nur allowlist-gelockte
Meta-Ollama-Modelle (Text: Llama 3.2 1B/3B, Bildanalyse: freigegebenes
Vision-Modell wie `llama3.2-vision` oder Muse Glimmer). Fremdmodelle
(z. B. Qwen) werden bereits bei der Konfiguration abgewiesen. Die Demo
zeigt Modellstatus und Modell-ID offen an (`/contextflow/ml-status`,
Statuszeilen, Ergebnis-Pills).

Kurzstart (lokal, synthetisch, `127.0.0.1`):

```bat
start.bat demo --port 5088
```

Details, 3-Minuten-Demo und Grenzen:
[ContextFlow-Hackathon-README](docs/hackathon/contextflow/README.md).
Für eine installierte Anwendung wird der Meta-Key unter
**Admin → Mini-Services → Vision/ML** eingegeben und verschlüsselt
gespeichert. Der lokale Demo-Starter liest `MODEL_API_KEY` aus der
Prozessumgebung oder der Eltern-`.env` ausschließlich in den Arbeitsspeicher;
der Schlüssel wird nicht gespeichert oder protokolliert. Ohne Key läuft
nur die lokale/Mock-Demo; ein Cloud-Live-Erfolg wird nicht behauptet.

### Hackathon judges: run and verify the live Meta demo

Use a fresh checkout and install the project dependencies once:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e .
$env:CONTEXTFLOW_VISION_PROVIDER = "meta"
start.bat demo --port 5088 --fresh
```

On Linux/macOS, create `.venv` with `python3 -m venv .venv`, install with
`.venv/bin/python -m pip install -e .`, then launch with
`CONTEXTFLOW_VISION_PROVIDER=meta .venv/bin/python tools/contextflow_demo.py --port 5088 --fresh`.
For the demo, set your own `MODEL_API_KEY` in the process environment or in
the parent-folder `.env` (one directory above the checkout). The launcher
passes it only in memory to the synthetic demo; it is not persisted or logged.
For a regular installation, enter the key at **Admin → Mini-Services →
Vision/ML**; it is encrypted at rest. Never commit or show the key in a
recording.
Open `http://127.0.0.1:5088/contextflow/` and sign in as `demo` /
`demo-contextflow-1`. The isolated demo uses synthetic data and binds only to
localhost. A configured model badge alone is not proof of inference: show a
fresh successful response's model ID, result, tool calls/evidence, and usage
in the UI. The detailed [three-minute run of show and architecture map](docs/hackathon/contextflow/README.md#judge-quickstart-and-three-minute-demo)
covers both the live image flow and agent tool loop.

## Funktionen

- Dokumentenverwaltung mit Eingangskorb, Volltextindex, Vorschauen, Versionen,
  Prüfsummen, Wiederherstellung und nachvollziehbarer Änderungshistorie
- WebDAV, CalDAV, CardDAV und optional SFTP/SSHFS für Desktop-Programme wie
  LibreOffice, Thunderbird und Dateimanager
- CRM-Kontaktübersicht mit Suche, Filtern, Kommunikationshistorie,
  Änderungshistorie, Benutzerzuordnung und CardDAV-Synchronisation
- API- und schlüsselfreie Firmensuche über ausdrücklich angeklickte externe
  Suchlinks mit lokaler Dublettenprüfung und Vorschau der manuell eingefügten
  Felder; bestehende Kontaktdaten werden dabei nicht automatisch überschrieben
- lokale Adresssuche mit Vorschlägen ab drei Zeichen und automatischer
  Übernahme eindeutiger Angaben in Ort, Postleitzahl und Straße
- Kalender mit Serien, Erinnerungen, Einladungen, Status, Ressourcen,
  Buchungskonflikten und optionalem Google-Kalender-Abgleich
- Rechnungserstellung mit PDF/ZUGFeRD, Nummernkreisen, Vorlagen,
  CRM-Verknüpfung, Fälligkeiten, Zahlungshistorie, Ausbuchung uneinbringlicher
  Forderungen und Kundenakten-Export als ZIP mit Rechnungsdaten,
  Dokumentherkunft, SHA-256-Prüfsummen und Audit-Protokollen; EN16931/PDF-A
  wird verpflichtend mit dem automatisch installierten Standardvalidator geprüft
- einfache EÜR-Belegerfassung für Einnahmen und Ausgaben mit Originaldatei,
  Vollständigkeitsprüfung, EUR-/Umsatzsteuerberechnung, Prüfstatus,
  Jahresübersicht und CSV-/ZIP-Übergabe an den Steuerberater
- Fakturama-2-Quellanalyse und offene Migrations-Checkliste
  ([technische Referenz](docs/fakturama/FAKTURAMA_2_QUELLANALYSE.md),
  [Migrationsumfang](docs/fakturama/FAKTURAMA_MIGRATION.md)); ein
  Fakturama-Importer ist nicht implementiert
- datensparsame zentrale Fehlerberichte mit stabilem Fingerprint,
  Deduplizierung und optionalem eingeschränktem Error-Relay
- Offline-Installer-Cache für fertige Windows-, macOS-, Linux-, Android- und
  Docker-Artefakte mit Hashprüfung und gezielter Federation-Verteilung
- Git-unabhängige Anwendungsupdates über geprüfte HTTPS-Quellarchive mit
  Rollback bei Kopierfehlern und Versionsnachweis in `.simpleoffice-release.json`
- zweisprachige Oberfläche in Deutsch und Englisch
- Audit-, Rechte- und Freigabefunktionen für den gemeinsamen Betrieb

## Aktuelle Architektur-Erweiterungen

### Peer-Verwaltung und Blacklists

Master und normale Peers können andere Peers lokal sperren, Meldungen prüfen
und eigene Sperren als signierte Blacklist veröffentlichen. Andere Instanzen
übernehmen Listen nur von ausdrücklich abonnierten Quellen mit geprüftem,
festgelegtem Schlüssel. Lokale Sperren haben weiterhin Vorrang. Bedienung,
Meldungsablauf, manuelle Synchronisierung und Legacy-Grenzen beschreibt
[Peer-Verwaltung](docs/FEDERATION_PEER_VERWALTUNG.md).

### Zentrales, datensparsames Fehlerreporting

Unbehandelte Anwendungsfehler können mit einer kleinen technischen Diagnose an
den bekannten Master beziehungsweise einen optionalen Error-Relay weitergegeben
und dedupliziert als GitHub-Issue erfasst werden. Normale Clients benötigen
dafür keinen eigenen GitHub-Zugang und die Fehlerübertragung ist nicht an eine
bestehende Federation-Kopplung gebunden.

Der Grund für diese Trennung ist Sicherheit und Betriebsvereinfachung:
vollständige Logs und fachliche Nutzdaten sollen nicht automatisch übertragen
werden, während wiederkehrende Programmfehler trotzdem zentral erkannt werden
können. Architektur, Datenschutzentscheidungen, Deduplizierung und die Gründe
für den eingeschränkten Relay-Betrieb sind in
[Neuerungen: Fehlerreporting](docs/NEUERUNGEN_FEHLERREPORTING.md) beschrieben.
Die konkrete Betriebs- und Konfigurationsanleitung steht in
[GitHub-Fehlerberichte](docs/GITHUB_ERROR_REPORTING.md).

### Offline-Installer und Federation-Verteilung

Self-Deploy kann fertige Installationsartefakte dauerhaft lokal vorhalten.
Bekannte Federation-Peers erhalten zunächst nur einen Katalog und laden danach
gezielt die tatsächlich benötigten Pakete. Große Dateien werden chunkweise
übertragen und sowohl blockweise als auch vollständig geprüft.

Der Grund ist ein robuster Offline-Betrieb: Ein bereits geprüftes Paket soll
auch dann verfügbar bleiben, wenn GitHub oder das Internet nicht erreichbar
sind. Gleichzeitig soll eine Federation nicht automatisch mehrere Gigabyte
übertragen, nur weil Software grundsätzlich freigegeben ist.

Unterstützte Formate, Hash-/Chunk-Modell, GitHub-Actions-Import,
Admin-Konfiguration, Offline-Verhalten, Federation-Richtlinien und die Gründe
für die einzelnen Architekturentscheidungen sind in
[Neuerungen: Offline-Installer und Software-Verteilung](docs/NEUERUNGEN_OFFLINE_INSTALLER.md)
beschrieben.

### Update ohne Git-Abhängigkeit

Portable Installationen benötigen kein Git. `update.sh` und `update.bat` laden
dort den gewählten GitHub-Stand als HTTPS-Quellarchiv und schreiben die Revision
in `.simpleoffice-release.json`.

In einem Git-Klon aktualisieren dieselben Skripte dagegen den aktuellen Branch
per Fast-Forward vom konfigurierten Upstream. Ein Quellarchiv wird dort nie
über den Checkout gelegt. Unversionierte Dateien, die beim Update überdeckt
würden, werden vorher in einem benachbarten Sicherungsordner abgelegt.

Der Grund ist die Trennung von Entwicklung und Betrieb: Git bleibt ein gutes
Werkzeug für Entwickler, soll aber keine Laufzeitvoraussetzung für Desktop-,
Windows-, AppImage-, Docker- oder portable Installationen sein. Lokale
Laufzeitdaten wie `.venv`, `instance` und die Audit-Historie werden nicht als
Teil des Programmupdates ersetzt. Details, Sicherheitsgrenzen, Rollback und
offline nutzbare lokale Archive beschreibt
[Git-freies Update](docs/GIT_FREIES_UPDATE.md).

## Zielbild

SimpleOffice4Me soll zu einer selbst betriebenen, einfachen Dokumentenverwaltung
ausgebaut werden. Die fachliche und technische Erweiterung ist in
[docs/PAPERLESS_ERWEITERUNG.md](docs/PAPERLESS_ERWEITERUNG.md) beschrieben.

Schnelle, lokal erzeugte Vorschaubilder und PDF-/Office-Collagen laufen im getrennten
Indexdienst; Werkzeugerkennung, Installation, Grenzen und Deaktivierung stehen in
[docs/DOKUMENTVORSCHAU_INDEXDIENST.md](docs/DOKUMENTVORSCHAU_INDEXDIENST.md).

Der erste dateibasierte Eingangskorb mit Prüfsummen, Chronik und einem
neu aufbaubaren Index ist umgesetzt. Die Installation und der erste Scan stehen
in [docs/ERSTER_START.md](docs/ERSTER_START.md).

Das Konzept für normale Sync-Clients, externe Archive und föderierte Kataloge
steht in [docs/SYNC_FEDERATION.md](docs/SYNC_FEDERATION.md).

Die flexible Kontaktverwaltung und Thunderbird-Anbindung sind in
[docs/KONTAKTE.md](docs/KONTAKTE.md) beschrieben.
Filter und Benutzerfarben für die nachvollziehbare Kontakt-Historie stehen in
[docs/KONTAKT_HISTORIE.md](docs/KONTAKT_HISTORIE.md).

Der interne Kalender und die CalDAV-Planung stehen in
[docs/KALENDER.md](docs/KALENDER.md). Die rein lesende Prüfung von
iCalendar-Dateien vor dem Import ist in
[docs/ICS_VORSCHAU.md](docs/ICS_VORSCHAU.md) dokumentiert.
Mehrere Kalender, Rechte, Thunderbird-Synchronisation und die umgesetzten
Anforderungen aus RFC 5545, 4791, 6578 und 6764 beschreibt
[docs/CALDAV_RFC_IMPLEMENTIERUNG.md](docs/CALDAV_RFC_IMPLEMENTIERUNG.md).
Die Dashboard-Aufgaben werden dabei als persönliche CalDAV-`VTODO`-Sammlung
veröffentlicht und können beispielsweise in Thunderbird mit Fälligkeit,
Priorität, Kategorien und Alarmen bearbeitet werden.
Im Aufgabenboard unter **Fälligkeit ändern** lassen sich offene Wiedervorlagen
mit Datumsfristen verschieben oder erstmals terminieren. Die gewählte
Fristenansicht und Suchfilter bleiben aktiv. Serien, Uhrzeiten und vom Inventar
gesteuerte Fristen werden von dieser Schnellaktion nicht verändert.
Serientermine mit RRULE, Ausnahmen, Zeitzonen, Buchungskonflikten und
CalDAV-Zeitbereichsabfragen sind in
[docs/KALENDER_SERIEN_RFC5545.md](docs/KALENDER_SERIEN_RFC5545.md) beschrieben.
Lokale Kalendererinnerungen mit VALARM, Bestätigung und standardkonformem
Snooze dokumentiert
[docs/KALENDER_ERINNERUNGEN_RFC5545_9074.md](docs/KALENDER_ERINNERUNGEN_RFC5545_9074.md).
Status, Zeitbelegung, Priorität, Ort, Ressourcen und sichere
Konferenzzugänge nach RFC 5545/7986 beschreibt
[docs/KALENDER_METADATEN_RFC5545_7986.md](docs/KALENDER_METADATEN_RFC5545_7986.md).
Aus einem lesbaren Einzeltermin lässt sich unter **Wiedervorlage anlegen** eine
Aufgabe mit Fälligkeitsdatum in der eigenen Aufgabenliste erstellen. Der Termin
bleibt unverändert. Die Aufgabe führt zum Ausgangstermin zurück, solange die
aktuellen Kalender- und Terminrechte den Zugriff erlauben. Der lokale Rücklink
wird nicht mit der Aufgabe exportiert.
Sicher bereinigte HTML-Beschreibungen aus Thunderbird, die parallele
Reintextansicht und korrekte lokale Bearbeitungszeiten dokumentiert
[docs/KALENDER_HTML_BESCHREIBUNGEN.md](docs/KALENDER_HTML_BESCHREIBUNGEN.md).
Der optionale, ausschließlich manuell gestartete Google-Kalender-Abgleich mit
inkrementellen Sync-Tokens und expliziter Konfliktentscheidung steht in
[docs/GOOGLE_KALENDER_SYNC.md](docs/GOOGLE_KALENDER_SYNC.md).
Der sichere Einladungs-, Antwort-, Absage- und Gegenvorschlagsablauf nach
RFC 5546 ist in
[docs/ITIP_RFC_TERMINPLANUNG.md](docs/ITIP_RFC_TERMINPLANUNG.md) beschrieben.
Die optionale lokale CalDAV-Terminplanung mit privaten Inbox-/Outbox-
Sammlungen und datensparsamer Free/Busy-Abfrage beschreibt
[docs/CALDAV_SCHEDULING_RFC6638.md](docs/CALDAV_SCHEDULING_RFC6638.md).

Fristen, sichere manuelle Aussonderung und das Modell für reale sowie virtuelle
Objekte stehen in [docs/FRISTEN_UND_OBJEKTE.md](docs/FRISTEN_UND_OBJEKTE.md).

Für den sicheren öffentlichen Betrieb von Freigabelinks und CardDAV siehe
[docs/PROXY_HTTPS.md](docs/PROXY_HTTPS.md).

Schreibendes Öffnen und Speichern von Dokumenten mit LibreOffice über WebDAV
ist in [docs/LIBREOFFICE_WEBDAV.md](docs/LIBREOFFICE_WEBDAV.md) beschrieben.
Hierarchische Dateiverwaltung mit Nautilus, Windows Explorer, Finder und einem
eingehängten FreeFileSync-Ziel ist in
[docs/WEBDAV_DATEIVERWALTUNG.md](docs/WEBDAV_DATEIVERWALTUNG.md) dokumentiert.
Vollständige Teilbäume können für Inventarisierung und Synchronisation
[begrenzt und konsistent mit `PROPFIND Depth: infinity`](docs/WEBDAV_REKURSIVE_PROPFIND_RFC4918.md)
erfasst werden; Mitgliederzahl, Verschachtelung und Antwortgröße bleiben gegen
Überlastung geschützt.
Neue Dateien und Ordner erhalten außerdem
[plattformübergreifend sichere WebDAV-Namen](docs/WEBDAV_PORTABLE_DATEINAMEN.md):
Unicode-Normalisierung, Windows-Gerätenamen und Großschreibungs-/
Normalisierungskollisionen werden ohne stille Umbenennung geprüft.
Der inkrementelle Änderungsabgleich für kompatible Clients folgt
[RFC 6578](docs/WEBDAV_SYNC_RFC6578.md) und liefert große Bestände über
fortsetzbare, revisionsfeste Teil-Token statt unbeschränkter Antworten.
Schreibbare, atomare Datei- und Ordnereigenschaften für Desktop-Clients sind
unter [WebDAV-Eigenschaften nach RFC 4918](docs/WEBDAV_EIGENSCHAFTEN_RFC4918.md)
beschrieben.
Persistente Erstellungszeiten, HTTP-konforme Änderungszeiten und ausgewählte
Windows-/Office-WebDAV-Eigenschaften einschließlich sicherer COPY-/MOVE-
Semantik beschreibt
[WebDAV-Zeitstempel und MS-WDVME-Interoperabilität](docs/WEBDAV_ZEITSTEMPEL_MS_WDVME.md).
Optionale Speichergrenzen nach RFC 4331, 507-Fehler und der vollständige
Lebenszyklus von Office-Sperren einschließlich Refresh und gesperrter leerer
Ressourcen stehen in
[WebDAV-Speichergrenzen und robuste Locks](docs/WEBDAV_QUOTA_UND_LOCKS.md).
Die sichere Zuordnung von Lock-Token, ETags und Sync-Token zu genau der im
`If`-Header bezeichneten Ressource ist in
[WebDAV-Bedingungen nach RFC 4918](docs/WEBDAV_IF_HEADER_RFC4918.md) dokumentiert.
Die [einheitlichen HTTP-Vorbedingungen nach RFC 9110](docs/WEBDAV_HTTP_VORBEDINGUNGEN_RFC9110.md)
schützen PUT, DELETE, PROPPATCH, MKCOL, COPY und MOVE mit derselben ETag- und
Datumsreihenfolge vor verlorenen Änderungen.
Rekursive Ordnersperren, vererbte Lock-Discovery und Konfliktschutz für neue
Dateien nach RFC 4918 beschreibt
[WebDAV-Ordnersperren](docs/WEBDAV_COLLECTION_LOCKS_RFC4918.md).
Ganze Ordner lassen sich nach
[RFC 4918 serverseitig kopieren und verschieben](docs/WEBDAV_ORDNER_COPY_MOVE_RFC4918.md)
und [vorhandene Dateien mit Ziel-ETag oder Lock sicher per MOVE ersetzen](docs/WEBDAV_SICHERES_MOVE_ERSETZEN.md)
sowie
[Vorlagen und Dateien mit Ziel-ETag oder Lock sicher per COPY auf vorhandene Ziele übernehmen](docs/WEBDAV_SICHERES_COPY_ERSETZEN.md) und
[rekursiv löschen und einzeln wiederherstellen](docs/WEBDAV_ORDNER_LOESCHEN_RFC4918.md),
einschließlich Rechte-, Lock-, Quota-, Audit- und Rollback-Schutz.
Fortsetzbare Downloads, `If-Range`, bedingte GET-/HEAD-Anfragen und sichere
Mehrfachbereiche beschreibt
[WebDAV-Downloads nach RFC 9110](docs/WEBDAV_DOWNLOADS_RFC9110.md).
Kryptografisch prüfbare Uploads und vollständige sowie fortgesetzte Downloads
mit `Content-Digest`, `Repr-Digest` und sicherer Algorithmuswahl beschreibt
[WebDAV-Übertragungsintegrität nach RFC 9530](docs/WEBDAV_INTEGRITAET_RFC9530.md).
Getrennte, ablaufende Lese- und Schreibzugänge je Gerät sind in
[docs/WEBDAV_ZUGAENGE.md](docs/WEBDAV_ZUGAENGE.md) beschrieben.
Das [gemeinsame virtuelle Dateisystem mit vererbbaren Benutzerrechten und optionalem SFTP](docs/VIRTUELLES_DATEISYSTEM_SFTP.md)
stellt denselben erlaubten Dateibaum zusätzlich shellfrei für `sftp` und
`sshfs` bereit.
Wie diese Gerätezugänge zusätzlich auf genau einen Ordner begrenzt werden und
`COPY`, `MOVE`, Locks sowie Sync-Token nach dem Rechteprinzip aus RFC 3744
abgesichert sind, beschreibt
[docs/WEBDAV_ORDNERZUGAENGE_RFC3744.md](docs/WEBDAV_ORDNERZUGAENGE_RFC3744.md).
Die geschützte, rein lesende
[Principal- und Rechteerkennung nach RFC 3744/5397](docs/WEBDAV_PRINCIPAL_RECHTE_RFC3744_5397.md)
ermöglicht Desktop-Clients eine ressourcengenaue Read-only-Anzeige, ohne ACLs,
Freigaben oder Ordnergrenzen über WebDAV veränderbar zu machen.
Die bestätigte, hashgeprüfte Rückholung gelöschter Dateien und früherer
Dateiinhalte ohne stilles Überschreiben beschreibt
[docs/DATEI_WIEDERHERSTELLUNG.md](docs/DATEI_WIEDERHERSTELLUNG.md).
Der bestätigungspflichtige Import von Mail-Anhängen, Herkunftskennzeichnung,
Quarantäne und ClamAV-Betrieb sind in
[docs/ANHAENGE_CLAMAV.md](docs/ANHAENGE_CLAMAV.md) dokumentiert.
Wie neue und geänderte Dateien aus LibreOffice, FreeFileSync und Dateimanagern
optional vor jeder WebDAV-Veröffentlichung fail-closed mit ClamAV geprüft
werden, beschreibt
[docs/WEBDAV_UPLOADS_CLAMAV.md](docs/WEBDAV_UPLOADS_CLAMAV.md).
Die eigenständige Übertragung guter Offline-, Sidecar- und Suchkonzepte aus
TagSpaces ist in [docs/TAGSPACES_ANSAETZE.md](docs/TAGSPACES_ANSAETZE.md)
einschließlich Verbesserungen und Interoperabilitätsgrenzen beschrieben.
Die daraus abgeleitete, berechtigungsgebundene
[serverseitige WebDAV-Suche nach RFC 5323](docs/WEBDAV_SUCHE_RFC5323_TAGSPACES.md)
findet Namen, Größen, Zeitstempel und Dead-Property-Tags ohne Dateiinhalt oder
externe Suchdienste und liefert bei Schutzgrenzen keine irreführende Teilliste.

## Start und Update

Nach der ersten Anmeldung führt **Einrichten** schrittweise durch HTTPS,
getrennte App-Passwörter, Ordnerrechte sowie die Anbindung von Windows und
Linux per WebDAV, CalDAV, CardDAV und SFTP/SSHFS. Die vollständige
[Erststart- und Desktop-Anleitung](docs/ERSTSTART_UND_DESKTOP_SETUP.md) kann im
Assistenten auch als persönliche, geheimnisfreie Textdatei heruntergeladen
werden.

`start.sh` (Linux), `start.bat` (Windows) und `start.command` (macOS) erzeugen
die lokale Python-Umgebung, installieren die Anwendung und starten den
Ersteinrichtungs-Assistenten. Anschließend läuft die Anwendung mit dem
produktionsgeeigneten Waitress-WSGI-Server statt mit Flasks Entwicklungsserver.
Unter Windows spart ein vorbereitetes Projekt-venv die erneute pip-Installation
nur dann, wenn die Paketversionen auch die aktuelle `pyproject.toml` einschließlich
SFTP erfüllen und `pip check` erfolgreich ist. Fehlende oder veraltete Pakete
lösen die reguläre Installation aus; alte installierte Projektmetadaten reichen
nicht als Nachweis.
Konfiguration und Sicherheitsgrenzen stehen unter
[Produktionsbetrieb mit Waitress](docs/PRODUKTIONSBETRIEB.md). Updates laufen
mit `update.sh` oder `update.bat`. Portable Installationen nutzen das HTTPS-
Quellarchiv einer konkreten GitHub-Revision, Git-Klone den konfigurierten
Upstream. Archivgrenzen, Rollback, Versionierung und lokale/offline Archive sind in
[Git-freies Update](docs/GIT_FREIES_UPDATE.md) beschrieben.
Die technische CRA-Arbeitsakte, sichere Standardwerte, SBOM-Erzeugung,
Schwachstellenmeldung und die Release-Prüfung stehen in
[docs/CRA.md](docs/CRA.md), [docs/SECURITY.md](docs/SECURITY.md) und
[docs/RELEASE_SECURITY_CHECKLIST.md](docs/RELEASE_SECURITY_CHECKLIST.md).
Administratoren sehen unter **Administration → Inventar** die tatsächlich
laufende App-, Python- und SQLite-Version, geladene Module, relevante
Python-Pakete sowie erkannte externe Serverprogramme mit Versionsausgabe.
Jeder Benutzer kann unter **Einstellungen → Oberfläche** zwischen hellem,
dunklem und automatisch vom Betriebssystem übernommenem Design wählen.
Der [getrennte Dokumentindex](docs/PERFORMANCE_INDEXDIENST.md) hält Login,
Dashboard und WebDAV auch bei mehr als 50.000 Dateien reaktionsfähig und dokumentiert
Ressourcenpriorisierung, Fehlerverhalten und Abschaltung.
Die [schnelle Ansicht einzelner Dokumente](docs/SCHNELLE_DATEIANSICHT.md) verhindert
Vollbestandsläufe, Hashing und große Metadaten-Schreibvorgänge beim Öffnen einer Datei.

`restart.sh` startet die Anwendung neu und berücksichtigt aktive Indexer- und
SSH/SFTP-Dienste. Ein erneuter Aufbau lokaler Indizes kann ohne erneuten
Download der Quelldaten ausgelöst werden.
Der sichere OSM-Neuaufbau, die Importzähler sowie Laufzeit- und Fehlerdiagnose
für PDF/A/ZUGFeRD sind in
[OSM-Index und Rechnungsfinalisierung](docs/OSM_INDEX_UND_RECHNUNGSFINALISIERUNG.md)
dokumentiert.
Das fachliche Verhalten bei uneinbringlichen Forderungen beschreibt
[Uneinbringliche Rechnungen ausbuchen](docs/RECHNUNGEN_AUSBUCHEN.md).
Der feldweise Freigabeablauf für externe Kontaktänderungen und der Schutz
mehrwertiger CardDAV-/Thunderbird-Felder stehen in
[Externe Kontaktupdates und CardDAV-Datenerhalt](docs/EXTERNE_KONTAKTUPDATES_UND_CARDDAV.md).

## Voraussetzungen

- **CPython 3.14** ist die stabile Standardversion für Builds und neue
  Installationen. Produktions-Runtimes 3.11–3.14 werden unterstützt; Python
  3.15 wird experimentell und nicht als Release-Ziel geprüft. Python 3.10 und
  ältere Versionen, einschließlich Ubuntu 22.04-System-Python, sind nicht
  unterstützt. Die [Runtime-Policy](docs/PYTHON_RUNTIME_SUPPORT.md) erklärt
  Mindestversion, Neuinstallation und Standalone-Installation.
- ein aktueller Browser, zum Beispiel Firefox oder Chromium
- Ghostscript und eine Java-Laufzeit für die verpflichtende PDF/A-/EN16931-
  Rechnungsprüfung; der Mustang-Validator selbst wird automatisch installiert
- optionale Systemwerkzeuge für Dokumentvorschau, OCR, Bildverarbeitung,
  Virenprüfung und SSH/SFTP gemäß den verlinkten Betriebsanleitungen

## Tests

Die blockierenden Python-Regressionstests laufen bei Pull Requests auf CPython
3.14. CPython 3.11 bleibt installierbar, hat aber keinen eigenen CI-Lauf mehr.
Funktionsbezogene Tests befinden sich im Verzeichnis `tests/`.

### Optionales LiteLLM-Gateway

Lokalen oder externen LiteLLM-Betrieb über Administration → Mini Services konfigurieren.
Installation, Health/Verbindungstest, sichere Keys, Upgrade, Backup/Restore und
Deaktivierung: [LiteLLM-Betrieb](docs/LITELLM_OPERATIONS.md). Der MCP-Kern und seine
Benutzerrechte bleiben getrennt; LiteLLM ist standardmäßig deaktiviert.

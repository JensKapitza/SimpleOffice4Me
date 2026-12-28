# Konfigurationsregister

Stand: 2026-10-05, Codebasis `2abc3ef6a02c173304d6c23352f48497730b7068`.
Dieses Register ergänzt vorhandene Fachanleitungen. Es nennt statisch sichtbare
`SIMPLEOFFICE_`-Namen in getrackten Python-/Start-/Build-Dateien unter `app/`,
`tools/`, `.github/`, `android/apk/`, `desktop/` und im Projektstamm.
Tests und Dokumentationsbeispiele sind keine Quelle für zusätzliche Optionen.
Es ist kein Dump der Prozessumgebung: Es werden ausschließlich Namen und
Quellpfade aufgelistet, niemals tatsächlich konfigurierte Werte.

## Sicherheitsgrenzen und Prioritäten

- Funktionen zuerst über bestehende Oberflächen und Rechte konfigurieren.
  Prozessvariablen sind Betreiberkonfiguration und verleihen keine Fachrechte.
- Secrets über die vorhandene geschützte Bereitstellung setzen. Nicht in README,
  Issue, Shell-History, Screenshots, Export oder Repository-Konfiguration kopieren.
- Ein Secret-bezogener Name allein ist kein Geheimnis. Öffentliche Schlüssel,
  Bindungsmetadaten und private Tokens sind unterschiedliche Datenklassen.
- Mail-Passwortvariablen benötigen die exakte administrative Zielbindung aus
  [IMAP/SMTP](IMAP_SIEVE_EMAIL_ARCHIV.md). Keine beliebigen Prozess-Secrets als
  Mailpasswort referenzieren.
- Build-/Geräte-/Installationsvariablen sind teilweise intern verwaltet. Ein
  Fund in Quelltext ist kein Auftrag, ihn manuell zu setzen.
- Die [3.0-Capability-Registry](V3_BETRIEBSLEITFADEN.md) liest ihre Schalter aus
  der `v3`-Sektion der Einstellungsdatei (Admin → Capabilities 3.0); die
  früheren `SIMPLEOFFICE_V3_*_ENABLED`-Variablen sind entfernt. Andere Variablen
  besitzen eigene Defaults, Parser, Vorrangregeln und Grenzen in den verlinkten
  Quellen.

## Ergänzte Optionen und Verfeinerungen

### Öffentliche Repository-Arbeitszentrale

`repository_workspace.github_client_id` im vorhandenen `app-config.json`
aktiviert die optionale GitHub-App-Device-Anmeldung unter
`/repository-workspace/`. Der Standard ist leer; öffentliche Repository-Daten
bleiben ohne Anmeldung lesbar. `SIMPLEOFFICE_GITHUB_WORKSPACE_CLIENT_ID` ist
der optionale Prozess-Fallback, falls kein persistierter Wert vorliegt.
Es wird eine GitHub-App-Client-ID erwartet, kein Client-Secret und kein PAT.
Die App muss ausschließlich die dokumentierten Leseberechtigungen erhalten.
Quelle: `app/repository_workspace_auth.py`; Einrichtung und Grenzen:
[Repository-Arbeitszentrale](REPOSITORY_ARBEITSZENTRALE.md).

### Ausgehende Fehlerberichte

Die automatische Übertragung datensparsamer Diagnosen ist unter **Admin →
Einstellungen → Integrationen & Dienste → Automatische Fehlerberichte** persistent
deaktivierbar. `integrations.error_reporting_enabled` ist das ausgehende Gesamt-Gate;
es schaltet weder lokale Protokolle noch den Inbound-Collector auf einem Master ab.
`SIMPLEOFFICE_ERROR_REPORTING` wird nur bis zum ersten Speichern als Legacy-Opt-out
übernommen.

Der eingehende Collector wird separat über `integrations.error_relay_mode` mit
`auto`, `enabled` oder `disabled` gesteuert. `auto` folgt dem Master-Build-Modus;
damit bleibt die bisherige Standardaktivierung für Master-Builds erhalten.
Jede Admin-Änderung, die den öffentlichen Collector aktiviert, braucht eine
UI-Bestätigung.

### Öffentliches Federation-Verzeichnis

`integrations.federation_public_directory_enabled` steuert die nicht
authentifizierte Leseabfrage bereits explizit publizierter Peer-Profile. Der
sichere Standard ist deaktiviert. `SIMPLEOFFICE_FEDERATION_PUBLIC_DIRECTORY=1`
ist nur ein Legacy-Opt-in bis die persistente Admin-Einstellung gespeichert ist;
Registrierung, Auflösung und Rendezvous bleiben separat authentifiziert.

### Öffentliches Federation-Instanzprofil

`integrations.federation_profile_country` steuert nur das optionale, öffentliche
ISO-3166-Alpha-2-Land im lokalen Discovery-Profil. Der Standard ist leer;
`SIMPLEOFFICE_FEDERATION_COUNTRY` wird nur bis zum ersten Speichern migriert.

### Öffentliche Federation-Profil-URL

`integrations.federation_public_url` ist die optionale, persistente Basis-URL für
Profile und QR-Codes. Die vorhandene Federation-Endpoint-Validierung entfernt
unsichere Bestandteile; der Server ruft die URL beim Speichern nicht ab.
`SIMPLEOFFICE_FEDERATION_PUBLIC_URL` ist entfernt; es findet keine Migration
statt, die URL wird ausschließlich in der Admin-Oberfläche gepflegt.

### Tiefe Archivindexierung

Die Ressourcen-Grenzen werden in [archive_indexer.py](../app/archive_indexer.py)
ausgewertet. Der tiefe Archivindex ist zusätzlich als persistente Admin-Einstellung
`media.archive_deep_index_enabled` verfügbar. MB-Grenzen verwenden im Code
`1024**2` Bytes.

| Variable | Standard | Bedeutung / zulässige numerische Grenzen |
|---|---|---|
| `SIMPLEOFFICE_ARCHIVE_DEEP_INDEX` (entfernt) | `auto` | Entfernt; `media.archive_deep_index_enabled` (Standard an) gilt immer, enabled umgeht niemals CPU-/RAM-Prüfungen |
| `media.archive_max_load_per_cpu` (persistente Admin-Einstellung) | `0.75` | Lastschwelle pro CPU; `0.1–8.0` |
| `SIMPLEOFFICE_ARCHIVE_MAX_LOAD_PER_CPU` (entfernt) | `0.75` | Entfernt; `media.archive_max_load_per_cpu` gilt immer (Speichern prüft `0.1–8.0` streng, korrupte Datei = Standard) |
| `media.archive_min_free_memory_mb` (persistente Admin-Einstellung) | `384` | Mindestmenge freien RAM; `64–65536 MiB` |
| `SIMPLEOFFICE_ARCHIVE_MIN_FREE_MEMORY_MB` (entfernt) | `384` | Entfernt; `media.archive_min_free_memory_mb` gilt immer (korrupte Datei = Standard) |
| `media.archive_disk_reserve_mb` (persistente Admin-Einstellung) | `2048` | Freier Speicherplatz, der neben der 10-%-Scratch-Grenze erhalten bleibt; `128–1048576 MiB` |
| `SIMPLEOFFICE_ARCHIVE_DISK_RESERVE_MB` (entfernt) | `2048` | Entfernt; `media.archive_disk_reserve_mb` gilt immer (korrupte Datei = Standard) |
| `media.archive_member_yield_ms` (persistente Admin-Einstellung) | `2` | Pause je verarbeitetem Archiveintrag; `0–100 ms` |
| `SIMPLEOFFICE_ARCHIVE_MEMBER_YIELD_MS` (entfernt) | `2` | Entfernt; `media.archive_member_yield_ms` gilt immer (korrupte Datei = Standard) |
| `media.archive_max_members` (persistente Admin-Einstellung) | `20000` | Maximale Zahl katalogisierter Archiveinträge; `100–200000` |
| `SIMPLEOFFICE_ARCHIVE_MAX_MEMBERS` (entfernt) | `20000` | Entfernt; `media.archive_max_members` gilt immer (korrupte Datei = Standard) |
| `media.archive_max_member_mb` (persistente Admin-Einstellung) | `512` | Größter Eintrag, dessen Inhalt extrahiert wird; `1–8192 MiB` |
| `SIMPLEOFFICE_ARCHIVE_MAX_MEMBER_MB` (entfernt) | `512` | Entfernt; `media.archive_max_member_mb` gilt immer (korrupte Datei = Standard) |
| `media.archive_max_text_mb` (persistente Admin-Einstellung) | `8` | Gesamtes abgeleitetes Volltextbudget pro Archiv; `1–64 MiB` |
| `SIMPLEOFFICE_ARCHIVE_MAX_TEXT_MB` (entfernt) | `8` | Entfernt; `media.archive_max_text_mb` gilt immer (korrupte Datei = Standard) |
| `media.archive_max_text_per_member_mb` (persistente Admin-Einstellung) | `2` | Textbudget je Eintrag; `1–32 MiB` |
| `SIMPLEOFFICE_ARCHIVE_MAX_TEXT_PER_MEMBER_MB` (entfernt) | `2` | Entfernt; `media.archive_max_text_per_member_mb` gilt immer (korrupte Datei = Standard) |
| `media.archive_max_content_files` (persistente Admin-Einstellung) | `500` | Höchstzahl der Einträge für Inhaltsverarbeitung; `1–10000` |
| `SIMPLEOFFICE_ARCHIVE_MAX_CONTENT_FILES` (entfernt) | `500` | Entfernt; `media.archive_max_content_files` gilt immer (korrupte Datei = Standard) |
| `media.archive_max_compression_ratio` (persistente Admin-Einstellung) | `200` | Verhältnis unkomprimierter zu komprimierter Größe; `10–10000`; greift ab 1 MiB je Eintrag |
| `SIMPLEOFFICE_ARCHIVE_MAX_COMPRESSION_RATIO` (entfernt) | `200` | Entfernt; `media.archive_max_compression_ratio` gilt immer (korrupte Datei = Standard) |
| `SIMPLEOFFICE_ARCHIVE_OCR` (entfernt; war nie wirksam, kein Leser im Code) | `0` | Entfernt; `media.archive_ocr_enabled` unter `/admin/settings/documents-media` gilt immer; optionale OCR für unterstützte Bild-Einträge |

Erzwungene tiefe Indexierung hebt nicht Größen-, Pfad-, Scratch- oder
Kompressionsschutz auf. Das Scratch-Budget nutzt höchstens ein Zehntel des
freien Speichers und berücksichtigt zusätzlich die Reserve. Erhöhte Limits
zuerst an repräsentativen, nicht produktiven Archiven prüfen.

Mindest-RAM und Datenträgerreserve sind zusätzlich unter **Admin → Einstellungen
→ Dokumente & Medien** persistent konfigurierbar. Die Legacy-Variablen
`SIMPLEOFFICE_ARCHIVE_MIN_FREE_MEMORY_MB` und
`SIMPLEOFFICE_ARCHIVE_DISK_RESERVE_MB` werden nur bis zum Speichern der jeweiligen
Einstellung eingelesen; Änderungen gleichen vollständige abgeleitete
Archivindizes beim nächsten Indexlauf an. Die Pause je Archiveintrag gilt für
neu gestartete Indexläufe; `SIMPLEOFFICE_ARCHIVE_MEMBER_YIELD_MS` wird nur bis zum
Speichern dieses Werts als Startwert verwendet. Die Kataloggrenze gilt beim
nächsten Indexlauf; größere Archive werden als Teilindex markiert. Eintragsgröße
und Inhaltsanzahl begrenzen nur die Textextraktion: übersprungene Einträge bleiben
im Katalog und Originalarchive unverändert. Das Textbudget je Eintrag (Standard
2 MiB; zulässig 1–32 MiB) ist unter **Dokumente & Medien** persistent einstellbar;
die Legacy-Variable wird nur bis zum Speichern dieses Werts verwendet.

Die optionale OCR für Bilddateien in Archiven ist unter **Admin → Einstellungen
→ Dokumente & Medien** verfügbar. Sie ist standardmäßig deaktiviert und benötigt
das lokal installierte Tesseract. Die Einstellung gilt für neue bzw. erneut
gestartete Archivindizes; ein vorhandener vollständiger Index wird durch das
Deaktivieren nicht rückwirkend geändert. `SIMPLEOFFICE_ARCHIVE_OCR` wird nur als
Legacy-Startwert verwendet, bis die persistierte Medien-Einstellung gespeichert
wird. Größen-, Laufzeit- und Scratch-Limits bleiben unabhängig davon aktiv.

### OSM, Personaldaten, Chat und Druckfreigaben

| Variable | Standard / Grenze | Verwendung |
|---|---|---|
| `SIMPLEOFFICE_OSM_DOWNLOAD_RETRIES` | `5`, effektiv 1–10 | Legacy-Startwert bis eine persistierte Admin-Einstellung existiert; [OSM-Download](../app/osm_address_storage.py) |
| `SIMPLEOFFICE_OSM_MAX_DOWNLOAD_GIB` | `8`, effektiv 0–64 | Legacy-Startwert; 0 deaktiviert OSM-Downloads, danach maßgeblich ist `integrations.osm_max_download_gib` unter `/admin/settings/integrations`; [OSM-Download](../app/osm_address_storage.py) |
| `SIMPLEOFFICE_OSM_READ_TIMEOUT_SECONDS` | `300`, effektiv 30–3600 | Legacy-Timeout bis eine persistierte Admin-Einstellung existiert; danach maßgeblich ist `integrations.osm_download_read_timeout_seconds` unter `/admin/settings/integrations`; [OSM-Download](../app/osm_address_storage.py) |
| `SIMPLEOFFICE_OSM_FILTER_TIMEOUT` | Legacy-Startwert bis `integrations.osm_filter_timeout_seconds` unter `/admin/settings/integrations` gespeichert wird | [OSM-Aufbau](../app/osm_address_build.py) |
| `SIMPLEOFFICE_OSM_EXPORT_IDLE_TIMEOUT` | Legacy-Startwert bis `integrations.osm_export_idle_timeout_seconds` unter `/admin/settings/integrations` gespeichert wird | [OSM-Aufbau](../app/osm_address_build.py) |
| `SIMPLEOFFICE_PERSONNEL_TIME_AUTOSYNC` | `1` | Legacy-Startwert bis `integrations.personnel_time_autosync_enabled` gespeichert wird; `0/false/no/off` deaktivieren; fachliche Freigaben bleiben erforderlich |
| `SIMPLEOFFICE_PERSONNEL_TIME_AUTOSYNC_SECONDS` | `300`, effektiv 60–3600 | Legacy-Startwert bis `integrations.personnel_time_autosync_seconds` gespeichert wird; [Personalsynchronisierung](../app/personnel_time_analytics.py) |
| `SIMPLEOFFICE_CHAT_ATTACHMENT_MAX_BYTES` | Mindestens 1 Byte, höchstens 4 GiB; leer/ungültig bedeutet globales Upload-Limit | Legacy-Startwert für `media.chat_attachment_max_bytes`; nach Speicherung ist **Admin → Einstellungen → Dokumente & Medien** maßgeblich. |
| `SIMPLEOFFICE_PRINTERSHARE_PURGE_INTERVAL` | `60`, effektiv 30–3600 | Legacy-Startwert bis `integrations.printershare_purge_interval_seconds` gespeichert wird; [PrinterShare](../app/printershare.py) |

Dies sind lokale Verarbeitungslimits, keine Zusage über tatsächliche
Gesamtlaufzeit, RAM-Verbrauch, Netzleistung oder Mail-/Anhangsfreigabe.

OSM-Lese-Timeout, maximales Quelldownload-Limit und Downloadversuche sind unter
**Admin → Einstellungen → Integrationen & Dienste** persistent konfigurierbar.
Die Größenbegrenzung wird vor dem Request anhand der gemeldeten Dateigröße und
erneut für jeden tatsächlich gelesenen Datenblock geprüft. Ein Limit von 0
deaktiviert Downloads, bevor ein Netzwerkzugriff erfolgt. Die Retry-Anzahl
begrenzt Wiederholungen; der bestehende exponentielle Warteplan bleibt auf
höchstens 10 Sekunden begrenzt. Gespeicherte Einstellungen gelten für neue
Downloads und haben Vorrang vor `SIMPLEOFFICE_OSM_READ_TIMEOUT_SECONDS`,
`SIMPLEOFFICE_OSM_MAX_DOWNLOAD_GIB` und `SIMPLEOFFICE_OSM_DOWNLOAD_RETRIES`.
Diese Environment-Werte werden nur bis zum Speichern der persistenten
Einstellungen als begrenzte Legacy-Startwerte verwendet.

Das ClamAV-Zeitlimit, die Scanner-Auswahl (`scanner_choice`: `auto` mit ClamAV
zuerst, sonst `clamav`/`defender`; ungültig fail closed) und der optionale
explizite ClamAV-Scannerpfad (`clamav_scanner_path`) sind im
Administrationsbereich **Integrationen & Dienste** unter
**ClamAV-Sicherheitsprüfung** persistent konfigurierbar. Die gespeicherten Werte
gelten für neu gestartete Prüfungen; es gibt keine Umgebungsvariablen mehr
(`SIMPLEOFFICE_CLAMAV_TIMEOUT`, `SIMPLEOFFICE_SCANNER` und
`SIMPLEOFFICE_CLAMAV_SCANNER` sind entfernt).

Die globale Hintergrund-Synchronisation der Personaldaten und ihr Prüfintervall
sind unter **Admin → Einstellungen → Integrationen & Dienste →
Personaldaten-Synchronisation** persistent konfigurierbar. Die gespeicherten
Werte haben Vorrang vor `SIMPLEOFFICE_PERSONNEL_TIME_AUTOSYNC` und
`SIMPLEOFFICE_PERSONNEL_TIME_AUTOSYNC_SECONDS`; diese Variablen dienen nur als
begrenzte Startwerte, solange die jeweilige Einstellung noch fehlt. Die
Einstellung ersetzt nicht die separate Freigabe einer Synchronisation pro Peer
und Person.

Das PrinterShare-Bereinigungsintervall ist unter **Admin → Einstellungen →
Integrationen & Dienste → PrinterShare-Aufbewahrungsbereinigung** persistent
konfigurierbar. Es steuert nur den Prüfzyklus für bereits abgelaufene Druckjobs,
nicht deren Aufbewahrungsfrist. Die Einstellung wird beim nächsten Start des
Webprozesses übernommen; bis zur Speicherung dient
`SIMPLEOFFICE_PRINTERSHARE_PURGE_INTERVAL` als begrenzter Legacy-Startwert.

### Zugangsdaten, Geräte und Betriebsmetadaten

- `SIMPLEOFFICE_ANDROID_ACCOUNT` bezeichnet die lokale Android-Identität.
  `SIMPLEOFFICE_ANDROID_BOOTSTRAP_TOKEN` ist ein Secret für den vorhandenen
  Loopback-Bootstrap, kein öffentliches Login-Token; [Prüfung](../app/android_auth.py).
- Repository und Token für GitHub-Artefakte werden ausschließlich in der
  Admin-Oberfläche gepflegt (Software-Verwaltung → GitHub-Artefaktquelle);
  `SIMPLEOFFICE_GITHUB_ARTIFACT_REPOSITORY`, `SIMPLEOFFICE_GITHUB_ARTIFACT_TOKEN`
  und `SIMPLEOFFICE_GITHUB_ARTIFACT_TOKEN_FILE` sind entfernt. Keine Tokenwerte
  in den Dokumenten verwenden; [Artefaktkonfiguration](../app/software_artifact_config.py).
- Inbound-Token und Peer-Mapping des Resource Commander werden ausschließlich
  in der Admin-Oberfläche gepflegt (Federation → Resource Commander) und
  verschlüsselt gespeichert; `SIMPLEOFFICE_RESOURCE_COMMANDER_PEER_TOKENS`,
  `SIMPLEOFFICE_RESOURCE_COMMANDER_TOKEN` und der dynamische Präfix
  `SIMPLEOFFICE_RESOURCE_COMMANDER_TOKEN_<PEER>` sind entfernt. Eigene
  Commander-Tokens, kein Rückfall auf Federation-Tokens;
  [Commander-Zugangsdaten](../app/resource_commander_credentials.py).
- `SIMPLEOFFICE_FEDERATION_DIRECTORY_TOKEN` ist ein dienstspezifisches Secret;
  `SIMPLEOFFICE_FEDERATION_PUBLIC_KEY` ist dagegen öffentlicher Profilinhalt.
  Nicht gegenseitig ersetzen. Das Lizenz-Master-Token wird ausschließlich in
  der Admin-Oberfläche gepflegt (Lizenzierung → Master-Token);
  `SIMPLEOFFICE_LICENSE_MASTER_TOKEN` ist entfernt. Die Client-Ablehnung ist
  eine persistente Netzwerkeinstellung; `SIMPLEOFFICE_FEDERATION_REFUSE_BAD_CLIENT`
  ist entfernt; [Lizenz-/Clientprüfung](../app/license_routes.py).
- `SIMPLEOFFICE_RESTORE_ROOT` begrenzt den Wiederherstellungsort;
  [Recovery-Pfadprüfung](../app/replication_store.py) beachten.
- `SIMPLEOFFICE_CONTAINER_ROLE` trennt unter anderem Web- und Error-Relay-Rolle.
  `SIMPLEOFFICE_LOG_STDERR_ONLY` steuert die Logausgabe. Diese Rollen-/Logoptionen
  ersetzen weder Authentifizierung noch sensible Datenfilterung.
- `SIMPLEOFFICE_BUILD_BRANCH`, `SIMPLEOFFICE_BUILD_EPOCH`,
  `SIMPLEOFFICE_BUILD_NUMBER`, `SIMPLEOFFICE_BUILD_REVISION`,
  `SIMPLEOFFICE_VERSION` und `SIMPLEOFFICE_INSTALLATION_ID` sind Herkunfts-/
  Laufzeitmetadaten. Keine Version 3.0 vortäuschen, indem nur ein Wert geändert wird.
- `SIMPLEOFFICE_MUSTANG_JAR` wählt den Validator-Pfad und
  `SIMPLEOFFICE_GITHUB_ERROR_LABEL` das Fehler-Issue-Label. Einen Validator-Pfad
  nur auf geprüfte Artefakte richten; keine Validierung umgehen.

### Server-Bindung und Hintergrunddienste (Welle 8b)

Bind-Adresse, WSGI-Grenzen, Proxy-Hops, Container-Rolle und die
Hintergrunddienst-Schalter liegen persistent in der `server`-Sektion von
`settings.json` und werden unter **Admin → Einstellungen → Server** (DE/EN)
gepflegt. Kanonische Defaults, Grenzen, Normalisierung und strikte Prüfung
stehen in [server_config.py](../simpleoffice_server_config.py); der Launcher
([launcher.py](../tools/launcher.py)) und der Desktop-Start
([runtime_entry.py](../desktop/python-setup/runtime_entry.py)) lesen dieselbe
Sektion ohne App-Importe.

Vorrang überall: explizite Prozessumgebung (Start-Override aus CLI-Schaltern,
Systemd-Units oder Desktop-Shell) gewinnt über gespeicherte Werte, gespeicherte
Werte gewinnen über Defaults. Ein Start ohne jede Variable funktioniert immer;
keine Variable ist erforderlich. Ungültige Startwerte stoppen den Start mit
`RuntimeError`, statt mit Überraschungen zu starten.

| Einstellung | Standard | Zulässig |
|---|---|---|
| `server.host` | `127.0.0.1` | nicht leer, keine Leerzeichen |
| `server.port` | `8080` | `1–65535` |
| `server.wsgi_threads` | `4` | `1–64` |
| `server.wsgi_channel_timeout` | `120` | `10–3600` Sekunden |
| `server.trusted_proxy_hops` | `0` | `0–16` |
| `server.background_index_enabled` | an | boolesch |
| `server.osm_index_enabled` | an | boolesch |
| `server.datalogger_enabled` | an | boolesch |
| `server.mini_services_autostart` | an | boolesch |
| `server.container_role` | leer (Standardstart) | leer, `web`, `error-relay` |

Hinweise: Die Ersteinrichtungs-Datei (`instance/simpleoffice.json`, Host/Port
aus dem Einrichtungsdialog) wirkt nur noch als Default-Schicht unter gespeicherten
Werten. Die Desktop-Shell erzwingt weiterhin Loopback als Härtung und hält
ihre Hintergrunddienste aus. `start.sh`/`start.bat`-Schalter, die
Systemd-Unit (`simpleoffice4me.service`), `packaging/simpleoffice.env` und die
Desktop-Shell setzen nur noch explizite Start-Overrides. Ein Admin-Speichern
übernimmt die gerade wirksamen Werte; „Auf Standard zurücksetzen“ löscht die
gespeicherte Sektion. Alle Bind-Änderungen gelten nach einem Neustart des
Webprozesses.

## Register der statisch sichtbaren Namen

Die Quelle benennt eine Fundstelle; weitere Nutzer desselben Namens können
existieren. Defaults und Vorrang aus der Implementierung und passenden
Fachanleitung übernehmen. Auch intern verwaltete Namen und dynamische Präfixe
sind enthalten; das Register garantiert keine vollständige Inventarisierung
frei wählbarer Passwortvariablennamen oder aller externen Systemvariablen.

| Name | Quelle | Vorhandene Fachreferenz |
|---|---|---|
| `SIMPLEOFFICE_ALLOW_PUBLIC_REGISTRATION` (Legacy; keine direkte Aktivierung, Kontoanträge administrativ steuern) | [__init__.py](../app/__init__.py) | [Konten und Einladungen](KONTOANTRAEGE_UND_EINLADUNGEN.md) |
| `SIMPLEOFFICE_LOGIN_QR` (entfernt) | [login_qr.py](../app/login_qr.py) | Admin → Integrationen & Dienste → Login-QR-Codes; [Login-QR-Codes](LOGIN_QR_CODES.md) |
| `SIMPLEOFFICE_LOGIN_QR_LAN` (entfernt) | [login_qr.py](../app/login_qr.py) | Admin → Integrationen & Dienste → Login-QR-Codes; [Login-QR-Codes](LOGIN_QR_CODES.md) |
| `SIMPLEOFFICE_LOGIN_QR_PORTS` (entfernt) | [login_qr.py](../app/login_qr.py) | Admin → Integrationen & Dienste → Login-QR-Codes; [Login-QR-Codes](LOGIN_QR_CODES.md) |
| `SIMPLEOFFICE_LOGIN_QR_URLS` (entfernt) | [login_qr.py](../app/login_qr.py) | Admin → Integrationen & Dienste → Login-QR-Codes; [Login-QR-Codes](LOGIN_QR_CODES.md) |
| `SIMPLEOFFICE_AMAZON_ACCESS_KEY` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [INVENTAR_MARKETPLACE_SUCHEN](INVENTAR_MARKETPLACE_SUCHEN.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_AMAZON_PARTNER_TAG` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [INVENTAR_MARKETPLACE_SUCHEN](INVENTAR_MARKETPLACE_SUCHEN.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_AMAZON_SECRET_KEY` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [INVENTAR_MARKETPLACE_SUCHEN](INVENTAR_MARKETPLACE_SUCHEN.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_ANDROID` | [android_runtime.py](../android/apk/app/src/main/python/android_runtime.py) | [ANDROID_INTEGRATION](ANDROID_INTEGRATION.md) |
| `SIMPLEOFFICE_ANDROID_ABI` | [android-apk-build.yml](../.github/workflows/android-apk-build.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ANDROID_ACCOUNT` | [android_runtime.py](../android/apk/app/src/main/python/android_runtime.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ANDROID_BOOTSTRAP_TOKEN` | [android_runtime.py](../android/apk/app/src/main/python/android_runtime.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ANDROID_PYTHON` | [android-apk-build.yml](../.github/workflows/android-apk-build.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_DEEP_INDEX` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_DISK_RESERVE_MB` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MAX_COMPRESSION_RATIO` (entfernt) | [archive_indexer.py](../app/archive_indexer.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MAX_CONTENT_FILES` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MAX_LOAD_PER_CPU` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MAX_MEMBERS` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MAX_MEMBER_MB` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MAX_TEXT_MB` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MAX_TEXT_PER_MEMBER_MB` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MEMBER_YIELD_MS` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_MIN_FREE_MEMORY_MB` (entfernt) | [archive_settings.py](../app/archive_settings.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_ARCHIVE_OCR` (entfernt; war nie wirksam) | [archive_indexer.py](../app/archive_indexer.py) | Entfernt; Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_BACKGROUND_INDEX` (Start-Override; persistent `server.background_index_enabled` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [PERFORMANCE_INDEXDIENST](PERFORMANCE_INDEXDIENST.md) |
| `SIMPLEOFFICE_BUILD_BRANCH` | [software_distribution_core.py](../app/software_distribution_core.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_BUILD_EPOCH` | [docker-build.yml](../.github/workflows/docker-build.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_BUILD_NUMBER` | [docker-build.yml](../.github/workflows/docker-build.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_BUILD_REVISION` | [docker-build.yml](../.github/workflows/docker-build.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_CHAT_ATTACHMENT_MAX_BYTES` | [settings_store.py](../app/settings_store.py) | Legacy-Migration; die persistente Einstellung wird in [chat_routes.py](../app/chat_routes.py) angewendet |
| `SIMPLEOFFICE_CLAMAV_SCANNER` (entfernt) | [attachment_security.py](../app/attachment_security.py) | Admin → Integrationen & Dienste → ClamAV-Sicherheitsprüfung (`integrations.clamav_scanner_path`); [ANHAENGE_CLAMAV](ANHAENGE_CLAMAV.md) |
| `SIMPLEOFFICE_CLAMAV_TIMEOUT` (entfernt) | `120`, effektiv 5–900 | Persistente Einstellung `integrations.clamav_timeout_seconds` unter `/admin/settings/integrations`; [ClamAV-Anhänge](ANHAENGE_CLAMAV.md) |
| `SIMPLEOFFICE_CONTAINER_ROLE` (Start-Override; persistent `server.container_role` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md) |
| `SIMPLEOFFICE_DATALOGGER` (Start-Override; persistent `server.datalogger_enabled` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [DATENLOGGER_SENSOREN](DATENLOGGER_SENSOREN.md) |
| `SIMPLEOFFICE_DATALOGGER_TICK_SECONDS` (Legacy-Import) | [datalogger_store.py](../app/datalogger_store.py) | [DATENLOGGER_SENSOREN](DATENLOGGER_SENSOREN.md); bevorzugt über Datenlogger → Worker-Einstellungen konfigurieren |
| `SIMPLEOFFICE_DATA_DIR` | [runtime_entry.py](../desktop/python-setup/runtime_entry.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_DESKTOP` | [android_runtime.py](../android/apk/app/src/main/python/android_runtime.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_DOCUMENT_ADMINS` (entfernt) | [admin_lists.py](../app/admin_lists.py) | Admin → Benutzer → Admin-Listen; [ERSTSTART_UND_DESKTOP_SETUP](ERSTSTART_UND_DESKTOP_SETUP.md) |
| `SIMPLEOFFICE_DOCUMENT_ROOT` | [android_runtime.py](../android/apk/app/src/main/python/android_runtime.py) | [ERSTER_START](ERSTER_START.md) |
| `SIMPLEOFFICE_EBAY_CLIENT_ID` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [INVENTAR_MARKETPLACE_SUCHEN](INVENTAR_MARKETPLACE_SUCHEN.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_EBAY_CLIENT_SECRET` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [INVENTAR_MARKETPLACE_SUCHEN](INVENTAR_MARKETPLACE_SUCHEN.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_EBAY_MARKETPLACE_ID` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [INVENTAR_MARKETPLACE_SUCHEN](INVENTAR_MARKETPLACE_SUCHEN.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_ERROR_RELAY_ENABLED` (Legacy-Migration) | [error_relay.py](../app/error_relay.py) | Persistenter Modus `integrations.error_relay_mode`; [GITHUB_ERROR_REPORTING](GITHUB_ERROR_REPORTING.md) |
| `SIMPLEOFFICE_ERROR_REPORTING` (Legacy-Migration) | [github_error_reporter.py](../app/github_error_reporter.py) | Persistente Präferenz `integrations.error_reporting_enabled`; [GITHUB_ERROR_REPORTING](GITHUB_ERROR_REPORTING.md) |
| `SIMPLEOFFICE_ERROR_REPORT_URL` | [android-apk-build.yml](../.github/workflows/android-apk-build.yml) | [GITHUB_ERROR_REPORTING](GITHUB_ERROR_REPORTING.md) |
| `SIMPLEOFFICE_EXTENSION_HTTP_ALLOWLIST` (entfernt) | [v3_extensions.py](../app/v3_extensions.py) | Persistente Einstellung `extensions.http_allowlist` unter „V3-Erweiterungen“; [V3_EXTENSIONS](V3_EXTENSIONS.md) |
| `SIMPLEOFFICE_FEDERATION_ALLOW_LOOPBACK` | [federation_discovery_endpoint.py](../app/federation_discovery_endpoint.py) | [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_ALLOW_PRIVATE_TARGETS` | [federation_discovery_endpoint.py](../app/federation_discovery_endpoint.py) | [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_AUTOSCAN_COUNTRY` | Legacy-Startwert für die optionale Admin-Einstellung `integrations.federation_autoscan_country` | [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_AUTOSCAN_SECONDS` | `21600`, effektiv 3600–604800; Legacy-Startwert für `integrations.federation_autoscan_seconds` | [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_BOOTSTRAP_URLS` | [federation_discovery_service.py](../app/federation_discovery_service.py) | [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_COUNTRY` (Legacy-Migration) | [federation_local_profile.py](../app/federation_local_profile.py) | Persistente Präferenz `integrations.federation_profile_country`; [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_DIRECTORY_TOKEN` | [federation_discovery_http.py](../app/federation_discovery_http.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_FEDERATION_FINGERPRINT` | [federation_local_profile.py](../app/federation_local_profile.py) | [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_LABEL` | [federation_local_profile.py](../app/federation_local_profile.py) | [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_LAN_ADDRESS` | [android_runtime.py](../android/apk/app/src/main/python/android_runtime.py) | [AUDIO_STREAMER](AUDIO_STREAMER.md) |
| `SIMPLEOFFICE_FEDERATION_LAN_PORTS` | [federation_discovery_lan.py](../app/federation_discovery_lan.py) | [AUDIO_STREAMER](AUDIO_STREAMER.md) |
| `SIMPLEOFFICE_FEDERATION_PEER_ID` | [manual-browser-screenshots.yml](../.github/workflows/manual-browser-screenshots.yml) | [CHAT](CHAT.md) |
| `SIMPLEOFFICE_FEDERATION_PUBLIC_DIRECTORY` (Legacy-Migration) | [federation_discovery_http.py](../app/federation_discovery_http.py) | Persistente Präferenz `integrations.federation_public_directory_enabled`; [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_PUBLIC_KEY` | [federation_local_profile.py](../app/federation_local_profile.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_FEDERATION_PUBLIC_URL` (entfernt) | [federation_local_profile.py](../app/federation_local_profile.py) | Persistente Präferenz `integrations.federation_public_url`, ausschließlich Admin-Oberfläche; [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_FEDERATION_REFUSE_BAD_CLIENT` | [license_routes.py](../app/license_routes.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_FEDERATION_TOKEN` | [manual-browser-screenshots.yml](../.github/workflows/manual-browser-screenshots.yml) | [DEPLOYMENT](DEPLOYMENT.md) |
| `SIMPLEOFFICE_FIREWALL_AGENT_STATE` | [simpleoffice_firewall_agent.py](../simpleoffice_firewall_agent.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_FIREWALL_SOCKET` | [simpleoffice_firewall.py](../simpleoffice_firewall.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_FINTS_PRODUCT_ID` (entfernt) | [finance_fints.py](../app/finance_fints.py) | Persistente Einstellung `finance.fints_product_id` in der Administration unter FinTS; [FINANCE_STORAGE](FINANCE_STORAGE.md) |
| `SIMPLEOFFICE_GITHUB_ARTIFACT_REPOSITORY` (entfernt) | [software_artifact_config.py](../app/software_artifact_config.py) | Admin → Software-Verwaltung → GitHub-Artefaktquelle |
| `SIMPLEOFFICE_GITHUB_ARTIFACT_TOKEN` (entfernt) | [software_artifact_config.py](../app/software_artifact_config.py) | Admin → Software-Verwaltung → GitHub-Artefaktquelle (verschlüsselt) |
| `SIMPLEOFFICE_GITHUB_ARTIFACT_TOKEN_FILE` (entfernt) | [software_artifact_config.py](../app/software_artifact_config.py) | Admin → Software-Verwaltung → GitHub-Artefaktquelle (verschlüsselt) |
| `SIMPLEOFFICE_GITHUB_ERROR_LABEL` | [github_error_reporter.py](../app/github_error_reporter.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_GITHUB_ERROR_REPORTING` | [ci.yml](../.github/workflows/ci.yml) | [GITHUB_ERROR_REPORTING](GITHUB_ERROR_REPORTING.md) |
| `SIMPLEOFFICE_GITHUB_ERROR_REPOSITORY` | [github_error_reporter.py](../app/github_error_reporter.py) | [GITHUB_ERROR_REPORTING](GITHUB_ERROR_REPORTING.md) |
| `SIMPLEOFFICE_GITHUB_ERROR_TOKEN` | [github_error_reporter.py](../app/github_error_reporter.py) | [GITHUB_ERROR_REPORTING](GITHUB_ERROR_REPORTING.md) |
| `SIMPLEOFFICE_GITHUB_ERROR_TOKEN_FILE` | [github_error_reporter.py](../app/github_error_reporter.py) | [GITHUB_ERROR_REPORTING](GITHUB_ERROR_REPORTING.md) |
| `SIMPLEOFFICE_GITHUB_ERROR_TOKEN_SOURCE` | [ci.yml](../.github/workflows/ci.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_GOOGLE_AUTO_PROVISION` | [__init__.py](../app/__init__.py) | [SECURITY](SECURITY.md) |
| `SIMPLEOFFICE_GOOGLE_CALENDAR_ACCOUNTS_JSON` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [GOOGLE_KALENDER_SYNC](GOOGLE_KALENDER_SYNC.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_GOOGLE_CLIENT_ID` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [GOOGLE_DRIVE_SYNC](GOOGLE_DRIVE_SYNC.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_GOOGLE_CLIENT_SECRET` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [GOOGLE_DRIVE_SYNC](GOOGLE_DRIVE_SYNC.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_GOOGLE_CREDENTIALS_FILE` (Starter-Transport via `start.sh --google-json`, sonst Store) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [GOOGLE_OAUTH](GOOGLE_OAUTH.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_GOOGLE_DRIVE_MAX_MIB` (entfernt) | [marketplace_credentials.py](../app/marketplace_credentials.py) | [GOOGLE_DRIVE_SYNC](GOOGLE_DRIVE_SYNC.md); Admin → Integrationen → Marketplace & OAuth |
| `SIMPLEOFFICE_GOOGLE_REDIRECT_URI` | [__init__.py](../app/__init__.py) | [GOOGLE_DRIVE_SYNC](GOOGLE_DRIVE_SYNC.md) |
| `SIMPLEOFFICE_HOST` (Start-Override; persistent `server.host` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [DEPLOYMENT](DEPLOYMENT.md) |
| `SIMPLEOFFICE_INDEX_DELAY_SECONDS` | [index_worker.py](../tools/index_worker.py) | [PERFORMANCE_INDEXDIENST](PERFORMANCE_INDEXDIENST.md) |
| `SIMPLEOFFICE_INDEX_NICE` | [index_worker.py](../tools/index_worker.py) | [PERFORMANCE_INDEXDIENST](PERFORMANCE_INDEXDIENST.md) |
| `SIMPLEOFFICE_INDEX_RECONCILE_SECONDS` | [index_worker.py](../tools/index_worker.py) | [PERFORMANCE_INDEXDIENST](PERFORMANCE_INDEXDIENST.md) |
| `SIMPLEOFFICE_INDEX_YIELD_MS` | [index_worker.py](../tools/index_worker.py) | [PERFORMANCE_INDEXDIENST](PERFORMANCE_INDEXDIENST.md) |
| `SIMPLEOFFICE_INSTALLATION_ID` | [system_identity.py](../app/system_identity.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_INSTANCE_DIR` | [runtime_entry.py](../desktop/python-setup/runtime_entry.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_LICENSE_MASTER_TOKEN` (entfernt) | [license_secrets.py](../app/license_secrets.py) | Admin → Lizenzierung → Master-Token (verschlüsselt) |
| `SIMPLEOFFICE_LITELLM_PROVIDER_KEY` (kein Operator-Env; containerinterne Variable, Wert wird aus dem ML-Store injiziert) | [litellm_service.py](../app/litellm_service.py) | Admin Mini-Services Vision/ML; [LITELLM_OPERATIONS](LITELLM_OPERATIONS.md) |
| `SIMPLEOFFICE_LOG_STDERR_ONLY` | [applogging.py](../app/applogging.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_MAIL_CASE_FEDERATION_WORKER` (entfernt) | [federation_network.py](../app/federation_network.py) | Admin → Federation → Netzwerkeinstellungen (Standard an); [MAIL_VORGAENGE](MAIL_VORGAENGE.md) |
| `SIMPLEOFFICE_MAIL_ENV_CREDENTIAL_BINDINGS` | [mail_env_credentials.py](../app/mail_env_credentials.py) | [IMAP_SIEVE_EMAIL_ARCHIV](IMAP_SIEVE_EMAIL_ARCHIV.md) |
| `SIMPLEOFFICE_MAX_UPLOAD_MIB` (entfernt; war nie wirksam, Startup nutzt immer die Datei) | [__init__.py](../app/__init__.py) | Persistente Einstellung `media.upload_limit_mib` unter Einstellungen → Dokumente & Medien; 0 ohne feste Gesamtdateigrenze nur für unterstützte fortsetzbare Pfade (V1-Browser-Ordner; native SAF nur bei passender App-Bridge und aktueller gleichdatenträgerbasierter V1-Fähigkeit) / no fixed total-file cap only for supported resumable paths (V1 browser folders; native SAF requires compatible app bridge and current same-device V1 capability); [FOLDER_IMPORT_RECOVERY](FOLDER_IMPORT_RECOVERY.md), [DATEI_WIEDERHERSTELLUNG](DATEI_WIEDERHERSTELLUNG.md) |
| `SIMPLEOFFICE_MCP` | [manual-browser-screenshots.yml](../.github/workflows/manual-browser-screenshots.yml) | [CHATGPT_MCP](CHATGPT_MCP.md) |
| `SIMPLEOFFICE_MINI_SERVICES_AUTOSTART` (Start-Override; persistent `server.mini_services_autostart` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [DEPLOYMENT](DEPLOYMENT.md) |
| `SIMPLEOFFICE_MINI_SERVICES_CONFIG` | [simpleoffice_mini_core.py](../simpleoffice_mini_core.py) | [MINI_SERVICES](MINI_SERVICES.md) |
| `SIMPLEOFFICE_MINI_SERVICES_PYTHON` | [start.sh](../start.sh) | [MINI_SERVICES](MINI_SERVICES.md) |
| `SIMPLEOFFICE_MUSTANG_JAR` | [business_document_generation.py](../app/business_document_generation.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_NATIVE_PACKAGES` | [start.sh](../start.sh) | [MINI_SERVICES_REVIEW](MINI_SERVICES_REVIEW.md) |
| `SIMPLEOFFICE_OCR_THREADS` | [document_store_core.py](../app/document_store_core.py) | [ERSTER_START](ERSTER_START.md) |
| `SIMPLEOFFICE_OSM_CITY` | [launcher.py](../tools/launcher.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_OSM_DOWNLOAD_RETRIES` | [osm_address_storage.py](../app/osm_address_storage.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_OSM_EXPORT_IDLE_TIMEOUT` | Legacy-Startwert bis `integrations.osm_export_idle_timeout_seconds` unter `/admin/settings/integrations` gespeichert wird | [OSM_INDEX_UND_RECHNUNGSFINALISIERUNG](OSM_INDEX_UND_RECHNUNGSFINALISIERUNG.md) |
| `SIMPLEOFFICE_OSM_FILTER_TIMEOUT` | Legacy-Startwert bis `integrations.osm_filter_timeout_seconds` unter `/admin/settings/integrations` gespeichert wird | [OSM-Aufbau](../app/osm_address_build.py) |
| `SIMPLEOFFICE_OSM_FORCE` | [launcher.py](../tools/launcher.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_OSM_INDEX` (Start-Override; persistent `server.osm_index_enabled` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md) |
| `SIMPLEOFFICE_OSM_MAX_DOWNLOAD_GIB` | [osm_address_storage.py](../app/osm_address_storage.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_OSM_READ_TIMEOUT_SECONDS` | [osm_address_storage.py](../app/osm_address_storage.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_OSM_REGION` | [launcher.py](../tools/launcher.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_OSM_REINDEX_ON_START` | [start.bat](../start.bat) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_PERSONNEL_TIME_AUTOSYNC` | [personnel_time_analytics.py](../app/personnel_time_analytics.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_PERSONNEL_TIME_AUTOSYNC_SECONDS` | [personnel_time_analytics.py](../app/personnel_time_analytics.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_PIPER_MODEL` (entfernt) | [audio_output_engine.py](../app/audio_output_engine.py) | Persistente Einstellung `media.piper_model` unter Admin → Dokumente & Medien; [AUDIO_OUTPUT](AUDIO_OUTPUT.md) |
| `SIMPLEOFFICE_PORT` (Start-Override; persistent `server.port` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [AUDIO_STREAMER](AUDIO_STREAMER.md) |
| `SIMPLEOFFICE_PREVIEWS` | [preview_service.py](../app/preview_service.py) | [DOKUMENTVORSCHAU_INDEXDIENST](DOKUMENTVORSCHAU_INDEXDIENST.md) |
| `SIMPLEOFFICE_PREVIEW_MAX_BYTES` | [preview_service.py](../app/preview_service.py) | [DOKUMENTVORSCHAU_INDEXDIENST](DOKUMENTVORSCHAU_INDEXDIENST.md) |
| `SIMPLEOFFICE_PREVIEW_MAX_PIXELS` | [preview_service.py](../app/preview_service.py) | [DOKUMENTVORSCHAU_INDEXDIENST](DOKUMENTVORSCHAU_INDEXDIENST.md) |
| `SIMPLEOFFICE_PREVIEW_TIMEOUT_SECONDS` | [preview_service.py](../app/preview_service.py) | [DOKUMENTVORSCHAU_INDEXDIENST](DOKUMENTVORSCHAU_INDEXDIENST.md) |
| `SIMPLEOFFICE_PRINTERSHARE_PURGE_INTERVAL` | [printershare.py](../app/printershare.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_PROJECT_REPO_ROOTS` (entfernt) | [project_git.py](../app/project_git.py) | Admin → Projekt-Repositories (`projects.repo_roots`); [PROJECT_TRACKER](PROJECT_TRACKER.md) |
| `SIMPLEOFFICE_RESOURCE_COMMANDER_PEER_TOKENS` (entfernt) | [resource_commander_credentials.py](../app/resource_commander_credentials.py) | Admin → Federation → Resource Commander (verschlüsselt) |
| `SIMPLEOFFICE_RESOURCE_COMMANDER_TOKEN` (entfernt) | [resource_commander_credentials.py](../app/resource_commander_credentials.py) | Admin → Federation → Resource Commander (verschlüsselt); [FEDERATION_DISCOVERY_TRUST](FEDERATION_DISCOVERY_TRUST.md) |
| `SIMPLEOFFICE_RESOURCE_COMMANDER_TOKEN_` (entfernt; dynamischer Präfix) | [resource_commander_credentials.py](../app/resource_commander_credentials.py) | Admin → Federation → Resource Commander (Peer-Mapping, verschlüsselt) |
| `SIMPLEOFFICE_RESTORE_ROOT` | [replication_store.py](../app/replication_store.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_RSYNC_ENABLED` (nur direkter SFTP-Starter / Kindprozess-IPC; Mini Service nutzt gespeicherte Einstellung) | [sftp_server.py](../app/sftp_server.py) | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md); über Mini Services → SFTP konfigurieren |
| `SIMPLEOFFICE_RSYNC_MAX_BYTES` | Legacy-Startwert bis `network.rsync_max_bytes` unter `/admin/settings/network` gespeichert wird | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md) |
| `SIMPLEOFFICE_RSYNC_MAX_FILES` | Legacy-Startwert bis `network.rsync_max_files` unter `/admin/settings/network` gespeichert wird | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md) |
| `SIMPLEOFFICE_RSYNC_TIMEOUT` | `3600`, effektiv 30–86400 | Legacy-Startwert bis `network.rsync_timeout_seconds` unter `/admin/settings/network` gespeichert wird; [Rsync-Sitzungen](VIRTUELLES_DATEISYSTEM_SFTP.md) |
| `SIMPLEOFFICE_RUN_XRECHNUNG_INTEGRATION` | [ci.yml](../.github/workflows/ci.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_S3_CLOCK_SKEW_SECONDS` (entfernt) | [s3_settings.py](../app/s3_settings.py) | Admin → S3-Overlay (`s3.clock_skew_seconds`); [S3_OVERLAY](S3_OVERLAY.md) |
| `SIMPLEOFFICE_S3_MAX_STAGING_MIB` (entfernt) | [s3_settings.py](../app/s3_settings.py) | Admin → S3-Overlay (`s3.max_staging_mib`); [S3_OVERLAY](S3_OVERLAY.md) |
| `SIMPLEOFFICE_S3_MAX_UPLOAD_MIB` (entfernt) | [s3_settings.py](../app/s3_settings.py) | Admin → S3-Overlay (`s3.max_upload_mib`, leer folgt Request-Cap); [S3_OVERLAY](S3_OVERLAY.md) |
| `SIMPLEOFFICE_S3_OVERLAY_ENABLED` (entfernt) | [s3_settings.py](../app/s3_settings.py) | Admin → S3-Overlay (`s3.enabled`); [S3_OVERLAY](S3_OVERLAY.md) |
| `SIMPLEOFFICE_S3_OVERLAY_REGION` (entfernt) | [s3_settings.py](../app/s3_settings.py) | Admin → S3-Overlay (`s3.region`); [S3_OVERLAY](S3_OVERLAY.md) |
| `SIMPLEOFFICE_SCANNER` (entfernt) | [attachment_security.py](../app/attachment_security.py) | Admin → Integrationen & Dienste → ClamAV-Sicherheitsprüfung (`integrations.scanner_choice`); [ANHAENGE_CLAMAV](ANHAENGE_CLAMAV.md) |
| `SIMPLEOFFICE_SECRET_KEY` | [secret_key.py](../app/secret_key.py) | [ERSTER_START](ERSTER_START.md) |
| `SIMPLEOFFICE_SECURITY_ADMINS` (entfernt) | [admin_lists.py](../app/admin_lists.py) | Admin → Benutzer → Admin-Listen; [ANHAENGE_CLAMAV](ANHAENGE_CLAMAV.md) |
| `SIMPLEOFFICE_SENSOR_` (entfernt) | [datalogger_collectors.py](../app/datalogger_collectors.py) | Token steht direkt in der Quellenkonfiguration (`header_secret`), nie in der Umgebung; [DATENLOGGER_SENSOREN](DATENLOGGER_SENSOREN.md) |
| `SIMPLEOFFICE_SENSOR_ALLOWED_HOSTS` (entfernt) | [datalogger_collectors.py](../app/datalogger_collectors.py) | Persistente Einstellung `datalogger.allowed_hosts` in den Worker-Einstellungen; [DATENLOGGER_SENSOREN](DATENLOGGER_SENSOREN.md) |
| `SIMPLEOFFICE_SERVER_PEER_ID` | [server-deb-build.yml](../.github/workflows/server-deb-build.yml) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_SERVER_PUBLIC_URL` (nur Server-Container-Build; App liest Netzwerkeinstellungen) | [server-deb-build.yml](../.github/workflows/server-deb-build.yml) | Admin → Federation → Netzwerkeinstellungen; [SITE_VISITS](SITE_VISITS.md) |
| `SIMPLEOFFICE_SFTP_BIND` (nur direkter SFTP-Starter / Kindprozess-IPC; Mini Service nutzt gespeicherte Einstellung) | [sftp_server.py](../app/sftp_server.py) | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md); über Mini Services → SFTP konfigurieren |
| `SIMPLEOFFICE_SFTP_HOST_KEY` | [documents_core.py](../app/documents_core.py) | [ERSTSTART_UND_DESKTOP_SETUP](ERSTSTART_UND_DESKTOP_SETUP.md) |
| `SIMPLEOFFICE_SFTP_MAX_BYTES` (nur direkter SFTP-Starter / Kindprozess-IPC; Mini Service nutzt gespeicherte Einstellung) | [sftp_server.py](../app/sftp_server.py) | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md); über Mini Services → SFTP konfigurieren |
| `SIMPLEOFFICE_SFTP_MAX_CLIENTS` (nur direkter SFTP-Starter / Kindprozess-IPC; Mini Service nutzt gespeicherte Einstellung) | [sftp_server.py](../app/sftp_server.py) | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md); über Mini Services → SFTP konfigurieren |
| `SIMPLEOFFICE_SFTP_PASSWORD_AUTH` (nur direkter SFTP-Starter / Kindprozess-IPC; Mini Service nutzt gespeicherte Einstellung) | [sftp_server.py](../app/sftp_server.py) | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md); über Mini Services → SFTP konfigurieren |
| `SIMPLEOFFICE_SFTP_PORT` (nur direkter SFTP-Starter / Kindprozess-IPC; Mini Service nutzt gespeicherte Einstellung) | [sftp_server.py](../app/sftp_server.py) | [VIRTUELLES_DATEISYSTEM_SFTP](VIRTUELLES_DATEISYSTEM_SFTP.md); über Mini Services → SFTP konfigurieren |
| `SIMPLEOFFICE_SIP_BIND` | [simpleoffice_sip_runtime.py](../simpleoffice_sip_runtime.py) | [MINI_SERVICES_REVIEW](MINI_SERVICES_REVIEW.md) |
| `SIMPLEOFFICE_SKIP_INVOICE_VALIDATOR_BOOTSTRAP` | [install_invoice_validator.py](../tools/install_invoice_validator.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_SKIP_XRECHNUNG_VALIDATOR_BOOTSTRAP` | [install_xrechnung_validator.py](../tools/install_xrechnung_validator.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_SMTP_FROM` (entfernt) | [mail_smtp.py](../app/mail_smtp.py) | [KALENDER](KALENDER.md); über Mini Services → Mailversand (SMTP) konfigurieren |
| `SIMPLEOFFICE_SMTP_HOST` (entfernt) | [mail_smtp.py](../app/mail_smtp.py) | [KALENDER](KALENDER.md); über Mini Services → Mailversand (SMTP) konfigurieren |
| `SIMPLEOFFICE_SMTP_PASSWORD` (entfernt) | [mail_smtp.py](../app/mail_smtp.py) | [KALENDER](KALENDER.md); über Mini Services → Mailversand (SMTP) konfigurieren |
| `SIMPLEOFFICE_SMTP_PORT` (entfernt) | [mail_smtp.py](../app/mail_smtp.py) | [KALENDER](KALENDER.md); über Mini Services → Mailversand (SMTP) konfigurieren |
| `SIMPLEOFFICE_SMTP_STARTTLS` (entfernt) | [mail_smtp.py](../app/mail_smtp.py) | [KALENDER](KALENDER.md); über Mini Services → Mailversand (SMTP) konfigurieren |
| `SIMPLEOFFICE_SMTP_USER` (entfernt) | [mail_smtp.py](../app/mail_smtp.py) | [KALENDER](KALENDER.md); über Mini Services → Mailversand (SMTP) konfigurieren |
| `SIMPLEOFFICE_HTTPS` | [__init__.py](../app/__init__.py) | [PROXY_HTTPS](PROXY_HTTPS.md) |
| `SIMPLEOFFICE_TRUSTED_PROXY_HOPS` (Start-Override; persistent `server.trusted_proxy_hops` unter Admin → Server) | [__init__.py](../app/__init__.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [CHATGPT_MCP](CHATGPT_MCP.md) |
| `SIMPLEOFFICE_UPDATE_REF` | [release_updater.py](../tools/release_updater.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_V2_STORAGE_PASSWORD_FILE` | [runtime_keys.py](../app/v2/runtime_keys.py) | [V2_ENCRYPTED_RUNTIME_CUTOVER](V2_ENCRYPTED_RUNTIME_CUTOVER.md) |
| `SIMPLEOFFICE_V3_ACTIVITY_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.activity`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_ANDROID_OFFLINE_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.android_offline`); [ANDROID](ANDROID.md) |
| `SIMPLEOFFICE_V3_AUTOMATION_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.automation`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_CRM_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.crm`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_ENTITY_CONTEXT_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.entity_context`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_EXTENSIONS_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.extensions`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_FEDERATION_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.federation`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_FINANCE_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.finance`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_HEALTH_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.health`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_INBOX_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.inbox`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_JOBS_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.jobs`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_POLICY_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.policy`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_RELATIONS_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.relations`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_SAMPLE_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.sample`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_SEARCH_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.search`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_V3_WORKBOARD_ENABLED` (entfernt) | [v3_capabilities.py](../app/v3_capabilities.py) | Admin → Capabilities 3.0 (`v3.v3.workboard`); [V3_BETRIEBSLEITFADEN](V3_BETRIEBSLEITFADEN.md) |
| `SIMPLEOFFICE_VERSION` | [__init__.py](../app/__init__.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_VIDEO_PREVIEW_FRAMES` | [video_settings.py](../app/video_settings.py) | [VIDEO_VORSCHAU](VIDEO_VORSCHAU.md) |
| `SIMPLEOFFICE_WEBDAV_CLAMAV` (entfernt) | [__init__.py](../app/__init__.py) | Persistente Einstellung `network.webdav_clamav_enabled` unter Admin → Netzwerk; [WEBDAV_UPLOADS_CLAMAV](WEBDAV_UPLOADS_CLAMAV.md) |
| `SIMPLEOFFICE_WEBDAV_QUARANTINE_MIB` (entfernt) | [__init__.py](../app/__init__.py) | Persistente Einstellung `network.webdav_quarantine_mib` unter Admin → Netzwerk; [WEBDAV_UPLOADS_CLAMAV](WEBDAV_UPLOADS_CLAMAV.md) |
| `SIMPLEOFFICE_WEBDAV_QUOTA_MIB` (entfernt; war nie wirksam, Startup nutzt immer die Datei) | [__init__.py](../app/__init__.py), [settings_store.py](../app/settings_store.py) | [WEBDAV_QUOTA_UND_LOCKS](WEBDAV_QUOTA_UND_LOCKS.md) |
| `SIMPLEOFFICE_WORKER_ROOT` | [launcher.py](../tools/launcher.py) | Quelle und Ergänzungen oben |
| `SIMPLEOFFICE_WSGI_CHANNEL_TIMEOUT` (Start-Override; persistent `server.wsgi_channel_timeout` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [PRODUKTIONSBETRIEB](PRODUKTIONSBETRIEB.md) |
| `SIMPLEOFFICE_WSGI_THREADS` (Start-Override; persistent `server.wsgi_threads` unter Admin → Server) | [launcher.py](../tools/launcher.py) | [Server-Bindung oben](KONFIGURATIONSREGISTER.md); [PERFORMANCE_INDEXDIENST](PERFORMANCE_INDEXDIENST.md) |
| `SIMPLEOFFICE_ZUGFERD_VALIDATOR` | [business_document_generation.py](../app/business_document_generation.py) | [OSM_INDEX_UND_RECHNUNGSFINALISIERUNG](OSM_INDEX_UND_RECHNUNGSFINALISIERUNG.md) |

# Produktionsbetrieb mit Waitress

## Zweck und Nutzen

`start.sh`, `start.command` und `start.bat` starten SimpleOffice4Me mit
**Waitress** als produktionsgeeignetem WSGI-Server. Flask bleibt das
Webframework, aber sein nur für Entwicklung vorgesehener Server wird nicht
mehr verwendet. Damit entfällt die Meldung
`This is a development server. Do not use it in a production deployment.`
nicht durch Ausblenden, sondern durch den tatsächlichen Serverwechsel.

Waitress ist ein reiner Python-WSGI-Server, läuft auch unter Windows und
benötigt weder Compiler noch einen zusätzlichen Systemdienst. Die Umsetzung
folgt der [offiziellen Flask-Empfehlung für Waitress](https://flask.palletsprojects.com/en/stable/deploying/waitress/)
und der Python-WSGI-Spezifikation [PEP 3333](https://peps.python.org/pep-3333/).

## Installation und Bedienung

Ein normaler Start genügt:

```bash
./start.sh
```

Der Starter aktualisiert die lokale `.venv`, installiert dadurch auch
Waitress und startet anschließend den Einrichtungsassistenten beziehungsweise
die vorhandene Installation. Standardmäßig bleibt der Server ausschließlich
unter `127.0.0.1` erreichbar.

Beispiel für einen Rechner im internen Netz:

```bash
./start.sh --host 0.0.0.0 --port 8080 --threads 8
```

`0.0.0.0` ist nur eine Bind-Adresse. Im Browser wird die tatsächliche IP oder
der DNS-Name des Rechners verwendet. Ein öffentlicher Betrieb benötigt
weiterhin einen HTTPS-Reverse-Proxy.

## Konfiguration

| Startoption | Umgebungsvariable | Standard | Zulässiger Bereich |
|---|---|---:|---:|
| `--host ADRESSE` | `SIMPLEOFFICE_HOST` | Wert der Ersteinrichtung, gewöhnlich `127.0.0.1` | nicht leer, keine Leerzeichen |
| `--port PORT` | `SIMPLEOFFICE_PORT` | Wert der Ersteinrichtung, gewöhnlich `8080` | 1–65535 |
| `--threads ANZAHL` | `SIMPLEOFFICE_WSGI_THREADS` | 4 | 1–64 |
| `--channel-timeout SEKUNDEN` | `SIMPLEOFFICE_WSGI_CHANNEL_TIMEOUT` | 120 | 10–3600 |
| – | `SIMPLEOFFICE_WEBDAV_QUOTA_MIB` (entfernt) | 0 (deaktiviert) | 1–1.048.576 MiB oder 0; nur noch Admin-Einstellung (Netzwerk & Synchronisation) |
| – | `SIMPLEOFFICE_BACKGROUND_INDEX` | 1 | `0`/`false`/`off` deaktiviert den automatischen Indexdienst |
| – | `SIMPLEOFFICE_INDEX_YIELD_MS` | 1 | 0–100 ms Pause je Datei |

Die Thread- und Timeout-Werte entsprechen den dokumentierten
[Waitress-Serverargumenten](https://docs.pylonsproject.org/projects/waitress/en/stable/arguments.html#arguments-to-waitress-serve).
Ungültige Werte beenden den Start mit einer verständlichen Fehlermeldung,
anstatt unbemerkt einen anderen Wert zu verwenden.

Die maximale von Waitress angenommene HTTP-Anfrage wird automatisch an
das gespeicherte Uploadlimit beziehungsweise Flasks `MAX_CONTENT_LENGTH`
angeglichen (`SIMPLEOFFICE_MAX_UPLOAD_MIB` ist entfernt). Damit widersprechen
sich Proxy-, WSGI- und Anwendungsgrenze nicht innerhalb von SimpleOffice4Me.
Bei Einstellung 0 bleiben Waitress, LAN-Proxy und nicht dafür ausgelegte Pfade
auf 512 MiB beziehungsweise strengere Dienstbudgets je Anfrage begrenzt. Der
fortsetzbare Amazon-ZIP-Import und gewöhnliche V1-Einzeldatei-Import umgehen
keine Transportgrenze, sondern teilen die authentifizierte Übertragung in
bestätigte maximal 8-MiB-Anfragen. Nur die Gesamtdatei hat bei 0 keine feste
MiB-Grenze. V1 benötigt eine service-private Ablage auf demselben Dateisystem
wie das Ziel; die atomare Veröffentlichung darf kein bestehendes Original
überschreiben. Der Abschlussnachweis bleibt sieben Tage gültig und bindet
Wiederholungen an die ursprüngliche Dokument-ID. Ordner-, feste Archiv-,
Akten-, Shadow- und V2-Importe bleiben bis zur jeweiligen sicheren Anbindung
separate begrenzte Pfade. Der Server reserviert verfügbaren
Speicher für alle aktiven Zwischenübertragungen mit 256 MiB Reserve und hält die
private Zwischenablage außerhalb der Dokumentwurzel; aktive Uploads/Teil-Hashes
sind nicht als Dokumente indexiert oder im Dokument-Backup enthalten. Nach 24
Stunden ohne bestätigte Übertragungsaktivität wird aufgeräumt. Bei fehlender gültiger
Zwischenablage gilt der direkte Upload als Fallback. Archiv-/Entpack-,
Formularmetadaten- und Berechtigungsprüfungen bleiben wirksam.

## Voraussetzungen

- CPython 3.11–3.14 produktiv unterstützt; 3.15 bleibt experimentell gemäß
  [Runtime-Policy](PYTHON_RUNTIME_SUPPORT.md); Python 3.10 wird nicht unterstützt,
- ein freier TCP-Port,
- Schreibzugriff auf Projekt-, Instanz- und Dokumentordner,
- für öffentliche Erreichbarkeit ein vorgeschalteter TLS-Proxy wie Caddy,
  nginx oder Traefik.

Waitress wird über `pyproject.toml` installiert. Zugangsdaten oder Zertifikate
werden nicht in das Repository geschrieben.

## Sicherheit, Datenschutz und Rechte

- Der sichere Standard bleibt `127.0.0.1`; keine Netzfreigabe erfolgt
  automatisch.
- Flask-Debugmodus und Browser-Tracebacks bleiben deaktiviert.
- Ohne konfigurierte Proxy-Kette entfernt Waitress nicht vertrauenswürdige
  `X-Forwarded-*`-Header.
- Bei `SIMPLEOFFICE_TRUSTED_PROXY_HOPS` bleiben die Header bis zur bestehenden
  `ProxyFix`-Prüfung erhalten. Dann muss der Anwendungsport per Firewall oder
  lokaler Bind-Adresse ausschließlich für den Proxy erreichbar sein.
- Waitress stellt selbst kein TLS bereit. Passwörter, CardDAV und Freigabelinks
  dürfen über ein Netzwerk nur per HTTPS-Proxy angeboten werden.
- Dokument-, Kalender-, Kontakt- und Benutzerrechte werden nicht verändert.
  Der WSGI-Server entscheidet nicht über fachliche Berechtigungen.

Der Prozess sollte nicht als `root` laufen. Für Port 80 oder 443 übernimmt der
Reverse-Proxy die privilegierte Bindung und leitet intern beispielsweise an
`127.0.0.1:8080` weiter.

## Protokoll- und Formatkompatibilität

Flask stellt weiterhin dieselbe WSGI-Anwendung nach PEP 3333 bereit. HTTP,
WebDAV, CardDAV, CalDAV, ICS, Uploads und Downloads behalten ihre URLs und
Formate. Der Wechsel erfordert keine Änderung in Thunderbird, LibreOffice oder
im Browser.

Waitress arbeitet mit einem Prozess und mehreren Threads. Eingehende
Request-Daten werden gepuffert; Request-Streaming wird laut Flask-Dokumentation
nicht unterstützt. Große Uploads können deshalb temporären Speicher belegen.

## Fehler- und Ausfallverhalten

- Ist der Port belegt oder die Bind-Adresse ungültig, stoppt Waitress sichtbar.
- Fehlt eine Abhängigkeit, beendet bereits die Installation im Starter den
  Startvorgang.
- Ungültige Port-, Thread-, Timeout- oder Proxywerte stoppen vor dem Binden.
- Ein erschöpfter Thread-Pool verzögert weitere Anfragen, beschädigt aber keine
  Dokumente. Für parallele OCR- oder große Upload-Aufgaben kann die Threadzahl
  bewusst erhöht werden.
- Der Initialscan läuft in einem getrennten, niedrig priorisierten Prozess und
  schreibt seinen Status. Details stehen in
  [Performance und Indexdienst](PERFORMANCE_INDEXDIENST.md).

## Migration und Rückwärtskompatibilität

Es gibt keine Datenmigration. Vorhandene Einrichtung, Port, Dokumente,
Sitzungsschlüssel, Datenbanken und App-Passwörter bleiben gültig. Beim nächsten
Start wird nur die neue Python-Abhängigkeit installiert. Bestehende
Kommandozeilen ohne neue Optionen funktionieren unverändert.

## Tests

Automatisiert geprüft werden:

- sichere lokale Standardwerte,
- Port-, Thread-, Timeout- und Uploadgrenzen,
- explizite Umgebungsvariablen,
- Proxy-Kompatibilitätsmodus,
- verständliches Ablehnen ungültiger Werte,
- Linux-Hilfe und Optionsvalidierung,
- Optionsgleichheit des Windows-Starters,
- vollständige bestehende Anwendungstests.

## Bekannte Grenzen

- Waitress skaliert innerhalb eines einzelnen Prozesses. Mehrere Prozesse,
  Hochverfügbarkeit und Neustartüberwachung benötigen systemd, einen Container
  oder einen vergleichbaren Prozessmanager.
- TLS, HTTP/2, Rate-Limits und Komprimierung gehören weiterhin in den
  Reverse-Proxy.
- Ein laufender Prozess übernimmt geänderte Optionen erst nach einem Neustart.

## Deaktivierung oder Rückkehr

Ein Code-Rollback entfernt die Waitress-Abhängigkeit; Daten bleiben
unverändert. Für eine kurzfristige lokale Fehlersuche kann Flask weiterhin
manuell mit `python -m flask --app app run` gestartet werden. Dieser Weg ist
nur für Entwicklung vorgesehen und zeigt deshalb wieder die Warnung an.

## Electron-Testpaket für Intel-Macs

Der Desktop-Workflow baut die Intel-DMG `SimpleOffice4Me-macos-x64.dmg`
getrennt von `SimpleOffice4Me-macos-arm64.dmg`. Für Intel die
`x64`-Variante aus dem erfolgreichen Build verwenden und ihre Prüfsumme
mit der beigelegten `SHA256SUMS` vergleichen. Die Python-Anwendung ist
enthalten. Sie benötigt beim Endnutzer weder Homebrew noch System-Python,
bleibt lokal auf Loopback und verwendet den lokalen Benutzer-Datenordner.
Ein CI-Artefakt ist keine signierte oder notarisierte Veröffentlichung;
keine macOS-Schutzfunktionen dafür abschalten.

RapidOCR ist im Intel-Paket nicht eingebaut: Das aktuell eingesetzte
ONNX Runtime liefert kein passendes macOS-Intel-Wheel. Andere Pakete
bleiben unverändert. `cryptography` wird für Intel ohne Versionsrückschritt
mit statischem OpenSSL gebaut. Der Workflow prüft beide Binärarchitekturen
und startet die App aus der eingebundenen DMG mit einem Wegwerfprofil.

### Apple-Silicon-CI bei Runner-Ausfällen

Der Standard-Runner für das ARM64-DMG ist `macos-15`. Repository-Verwalter
können die Actions-Variable `SIMPLEOFFICE_MACOS_ARM64_RUNNER` ausdrücklich
auf `macos-26` setzen. Ein vorhandener Wert `macos-15`, eine leere Variable
oder andere Werte wählen `macos-15`; es werden keine beliebigen oder
selbst gehosteten Runner ausgewählt. Beide ARM64-Labels sind Standard-Runner
von GitHub, die Auswahl garantiert keine schnellere Zuteilung.
Die Intel-Variante bleibt separat auf `macos-15-intel`.

```text
ARM64: Standard / macos-15  ──→ macos-15 ──┐
       explizit macos-26    ──→ macos-26 ──┴─→ ARM64-DMG + gleiche Prüfungen
Intel:                       macos-15-intel → separates x64-DMG
```

Architekturprüfung, tatsächlicher DMG-Start, Prüfsummen und
Software-Stücklisten bleiben Pflicht. Der Build setzt für ARM64 die
Quellcode-Kompilierungszielversion auf macOS 13; ein erfolgreicher Start
auf macOS 15 ist kein Startnachweis auf macOS 13, 14 oder 26.
Siehe [GitHubs Runner-Referenz](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
Wiederholte Abbrüche vor dem ersten Jobschritt ohne Runner-Protokoll
sind getrennt von tatsächlichen Anwendungs- oder Paketierungsfehlern zu
behandeln. Keine CI-Freigabe anhand eines abgesagten Jobs.

# Freigegebene Remote-Anwendungen ansehen

Unter **Werkzeuge & Dienste → Remote-Anwendungen** sehen angemeldete Benutzer
die aktiven Freigaben für ihr eigenes Konto. Die Seite zeigt Namen,
Beschreibungen und gekennzeichnete Favoriten. Wenn die Liste leer ist, kann
ein Administrator eine Anwendung dem Konto zuweisen.

Administratoren verwalten den Katalog weiterhin unter **System → Fernzugriff**.
Dort wählen sie beim Veröffentlichen einer lokal installierten Anwendung die
berechtigten Benutzer aus. Anwendungen ohne Benutzerzuordnung bleiben in der
Verwaltung sichtbar. Änderungen an Freigaben werden beim nächsten Laden der
Benutzeransicht berücksichtigt.

Der Status oberhalb der Liste gibt an, ob der Windows-Host unterstützt wird
und der Begleitagent eingerichtet, aktiv, inaktiv oder im Beenden begriffen
ist. Wenn die Statusabfrage fehlschlägt, bleiben die zugewiesenen Anwendungen
sichtbar. Für den Status zählt die letzte gültige Meldung des Begleitagenten
innerhalb der vergangenen 15 Sekunden. Prozess-ID und Zeitstempel müssen
als ganze JSON-Zahlen vorliegen, die Prozess-ID im Plattformbereich und
die Instanzkennung als Zeichenkette. Ungültige oder nicht endliche Werte
werden als inaktiv behandelt, ohne Prozessabfrage. Start und
Fensterübertragung sind weitere Ausbaustufen.

## Linux: feste Profile im Adminbereich

Unter **Administration → SimpleOffice Remote → Linux-App-Profile** können
Admins die mitgelieferten Profile aktivieren oder deaktivieren. Die Einstellung
gilt für diese SimpleOffice-Instanz, unabhängig davon, ob der Admin sie im
Browser, in der Desktop-App oder in der Android-APK am Linux-Server bedient.
Alle Profile sind standardmäßig aus. Aus der Oberfläche werden nur Profil-ID
und gewünschter Zustand angenommen, keine Pfade, Argumente oder Befehle.

| Profil | Vorgesehene virtuelle Auflösung | Vorgabe für einen späteren Startdienst |
| --- | --- | --- |
| LibreOffice | 1280 × 800 | Eigenes Anwendungsprofil je Sitzung, keine Wiederverwendung einer Host-Instanz. |
| Nautilus | 1024 × 720 | Privater D-Bus pro Sitzung; zugewiesener Arbeitsordner, kein Host-Dateisystem. |
| GIMP | 1280 × 900 | Eigene Instanz mit privatem Konfigurationsverzeichnis. |
| Gedit | 1024 × 720 | Privater D-Bus pro Sitzung. |
| Evince | 1024 × 800 | Privater D-Bus pro Sitzung. |
| Inkscape | 1280 × 900 | Privates Konfigurationsverzeichnis. |

Das Aktivieren installiert nichts, startet nichts und gibt anderen Konten
keinen Zugriff. Der Bildschirm zeigt deshalb ausdrücklich, dass der
Startdienst fehlt. Die spätere Verfügbarkeitsprüfung muss im App-Dienst
statt im SimpleOffice-Webcontainer erfolgen. Ein eigener Xvfb-Bildschirm
ist keine Dateisystem-Sandbox. Die Windows-EXE-Freigaben werden separat
verwaltet und bleiben unverändert.

Hintergrund:
[LibreOffice-Startparameter](https://help.libreoffice.org/latest/de/text/shared/guide/start_parameters.html),
[GIMP-Instanzoptionen](https://www.gimp.org/man/gimp.html) und
[Gio-Anwendungsinstanzen](https://docs.gtk.org/gio/class.Application.html).

## Eigene Instanz (Teilumfang #1593)

Die Remote-Anwendungsseite zeigt unabhängig vom Companion-Agent und dessen
Betriebssystem die lokale Zeit der laufenden Instanz mit UTC-Offset und
Zeitzonenbezeichnung. Bei Dokumentberechtigung sind die Kapazitätswerte
des konfigurierten Dokument-Dateisystems und der bestehende Dokumentbrowser
verfügbar; ein Entzug der Berechtigung sperrt die Werte und den Einstieg.
Die bestehende Dokumentroute prüft ihre Berechtigungen weiterhin selbst.

Es wird kein Host-Dateisystem durchsucht und kein SMART-Kommando ausgeführt.
Im Container gelten die Messwerte für die Sicht der laufenden Instanz auf
das konfigurierte Dateisystem, nicht für den gesamten physischen Host.
Fehlende Speichermesswerte werden als nicht verfügbar angezeigt. SMART ist
standardmäßig unbekannt; ein optionaler, administrativ bereitgestellter
Gesundheitsbericht kann unten eingerichtet werden. Die Zeit ist eine
Momentaufnahme beim Seitenaufruf.
Der bisherige Windows-Katalog bleibt separat und unverändert freigegeben.
Externe Agenten, Befehlsausführung und GUI-Sitzungen sind nicht Bestandteil
dieses Teilumfangs.

### Typisierter lokaler Katalog

Die angemeldete Benutzeransicht und `GET /remote/apps/capabilities` verwenden
denselben Katalog. Die JSON-Antwort enthält `source: "local"`, `version: 1`
und `capabilities` mit den festen IDs `clock`, `storage`, `smart` und
`documents`. Jeder Eintrag besitzt `kind` (status oder web) und `status`
(available, denied oder unavailable). Nur verfügbare Statuswerte enthalten
`value` (Zeit und Zeitzone oder Speicherwerte in Bytes); nur der freigegebene
Dokumentbrowser enthält `href`. Ein freigegebener frischer SMART-Bericht
enthält nur `healthy` (0 oder 1) und `checked_at` (Unix-Sekunden).
Der lokale Katalog ist nicht die Identität eines gekoppelten Peers.

Die Abfrage verwendet ausschließlich die aktuelle Sitzung und das konfigurierte
Dokument-Dateisystem, ignoriert URL-Parameter zur Agenten-, Pfad- oder
Benutzerauswahl und liefert private, nicht cachebare Antworten. Der bestehende
Dokumentbrowser prüft das Recht beim tatsächlichen Zugriff erneut. Diese
Schnittstelle führt keine Befehle aus und veröffentlicht keine Hostpfade,
Tokens oder Windows-Startprofile.

### Optionaler SMART-Zustandsbericht (Linux)

Der vorhandene Offline-Konverter kann aus einer bereits erfassten smartctl-JSON-
Ausgabe einen datensparsamen Gesundheitsbericht erzeugen:

```sh
python -m tools.datalogger_smart_snapshot --health-report --output /absolute/report.json < smartctl.json
```

Der optionale CLI-Parameter `--output` ersetzt das ausdrücklich gewählte Ziel
erst nach erfolgreicher Konvertierung atomar mit einer privaten temporären
Datei im selben Verzeichnis (POSIX-Modus 0600). Das Verzeichnis muss bereits
existieren und vor anderen Schreibzugriffen geschützt sein. Der lesende
SimpleOffice-Prozess benötigt Zugriff auf die neue Datei, etwa über dieselbe
UID. Ein vorhandener Symlink am Ziel wird ersetzt, nicht verfolgt. Bei einem
Konvertierungs- oder Schreibfehler bleibt ein vorhandener Bericht unverändert
und kann bis zu seiner ursprünglichen Ablauffrist sichtbar bleiben.
Bei `--output` werden bereits abgelaufene (mindestens 120 Sekunden alte)
oder in der Zukunft liegende Messungen vor dem Schreiben abgewiesen; der
bisherige Bericht bleibt unverändert. Die Zeitprüfung wird nach der Synchronisierung
der temporären Datei unmittelbar vor dem atomaren Ersetzen wiederholt; bei
Ablauf oder Uhrzeitrücksprung wird die temporäre Datei entfernt. Der Leser
prüft die Messzeit weiterhin selbst. Ohne `--output` bleibt die bisherige
Offline-Konvertierung auf stdout auch für historische Messungen erhalten.
Nur das feste, absolute Ziel über `SIMPLEOFFICE_SMART_STATUS_FILE` angeben;
in Docker/Podman ein separates Verzeichnis lesbar einbinden, keine Geräte,
Hostdateien oder Sockets für den Webserver freigeben. Der Bericht enthält
ausschließlich Schema, den ursprünglichen smartctl-Zeitstempel
`local_time.time_t` und das Ergebnis der SMART-Gesundheitsprüfung. Kopieren
oder Neuschreiben eines alten Berichts verlängert die Gültigkeit nicht.
Fehler bei der Erfassung dürfen nicht zu einem künstlichen positiven Befund
führen. Der Bericht verfällt nach 120 Sekunden; ein Betreiberjob muss bei
Bedarf echte neue Messungen bereitstellen. SimpleOffice startet diesen Job
nicht selbst und führt weder smartctl noch sudo aus.

Nur Administratoren sehen die Messung im bestehenden lokalen Katalog (HTML
und private JSON-Antwort); andere Konten lösen keinen Dateizugriff aus.
Der Dateizugriff ist auf reguläre Dateien, maximal 4096 Byte, striktes Schema,
gültige Zeit und zulässige Gesundheitswerte begrenzt. Symlink/FIFO, alte,
zukünftige oder fehlerhafte Berichte bleiben nicht verfügbar. Es wird kein
Laufwerksname, Pfad, Seriennummer oder Rohbericht veröffentlicht.
Die Oberfläche zeigt die absolute UTC-Messzeit als Stand beim Seitenaufruf.
Der Link „Status aktualisieren“ lädt die bestehende GET-Seite erneut; kein
Hintergrundscan. Der Bericht ist eine vom Betreiber bereitgestellte Messung für genau das
konfigurierte Laufwerk, keine unabhängige kryptografische Bestätigung, keine
Zuordnung zum Dokument-Dateisystem und keine Garantie für alle Datenträger.
Echte Hardwaremessung, weitere Geräte und Freigabe an Peers bleiben offen.

### Uhrzeit eines gekoppelten Peers / Paired peer clock

TCP-Verbindungsaufbau und TLS-Handshake verwenden gemeinsam das verbleibende
Verbindungszeitbudget. Bei ausgeschöpftem Budget oder fehlgeschlagenem TLS
wird der Socket geschlossen; Zertifikatsprüfung und geprüfter Hostname
bleiben verpflichtend. / TCP connect and TLS handshake share the remaining
connection budget; failure closes the socket without weakening verification.

Bei einer expliziten Uhrzeitabfrage prüft SimpleOffice die lokale Peer-Freigabe,
Vertrauensstufe, Metadatenpolicy, HTTPS-Ziel und Zugangsdaten vor dem Abruf und
erneut vor der Rückgabe. Wurde die Freigabe während des Abrufs entzogen oder
das Ziel beziehungsweise der Token geändert, wird das erhaltene Ergebnis
verworfen. Die zweite Prüfung ist eine lokale Momentaufnahme, keine
verteilte Transaktion; sie sendet keine weitere Anfrage an den Peer.

For an explicit peer clock request, SimpleOffice checks local peer permission,
trust, metadata policy, HTTPS origin and credential again before returning the
result. An in-flight result is discarded if authorization is withdrawn or the
target or credential changes. This second check is a local snapshot, not a
distributed transaction; it makes no additional peer request.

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
Fehlende Speichermesswerte werden als nicht verfügbar angezeigt; SMART
bleibt unbekannt. Die Zeit ist eine Momentaufnahme beim Seitenaufruf.
Der bisherige Windows-Katalog bleibt separat und unverändert freigegeben.
Externe Agenten, Befehlsausführung, GUI-Sitzungen und autorisierte SMART-
Telemetrie sind nicht Bestandteil dieses Teilumfangs.

### Typisierter lokaler Katalog

Die angemeldete Benutzeransicht und `GET /remote/apps/capabilities` verwenden
denselben Katalog. Die JSON-Antwort enthält `source: "local"`, `version: 1`
und `capabilities` mit den festen IDs `clock`, `storage`, `smart` und
`documents`. Jeder Eintrag besitzt `kind` (status oder web) und `status`
(available, denied oder unavailable). Nur verfügbare Statuswerte enthalten
`value` (Zeit und Zeitzone oder Speicherwerte in Bytes); nur der freigegebene
Dokumentbrowser enthält `href`. SMART enthält noch keine Messwerte.
Der lokale Katalog ist nicht die Identität eines gekoppelten Peers.

Die Abfrage verwendet ausschließlich die aktuelle Sitzung und das konfigurierte
Dokument-Dateisystem, ignoriert URL-Parameter zur Agenten-, Pfad- oder
Benutzerauswahl und liefert private, nicht cachebare Antworten. Der bestehende
Dokumentbrowser prüft das Recht beim tatsächlichen Zugriff erneut. Diese
Schnittstelle führt keine Befehle aus und veröffentlicht keine Hostpfade,
Tokens oder Windows-Startprofile.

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

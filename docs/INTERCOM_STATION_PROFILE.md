# SimpleOffice4Me-Serverprofil „Klingelstation“

**Stand: lokale Startvorschau mit optionalem Etagenempfänger.** Mesh,
Gegensprechen, Synchronisierung, ein vorkonfiguriertes Pi-Image und
Geräteabnahme sind noch offen.

## Ein Produkt, zwei Betriebsarten

- **Vollserver:** bisheriger Start und unveränderter Funktionsumfang.
- **Klingelstation:** gleiches Projekt, dieselbe Distribution und gemeinsame
  UI-Bausteine. Der Pi kann allein betrieben oder als eingeschränkter Peer
  mit einem Vollserver verbunden werden. Auf dem Display startet die
  einfache Klingeloberfläche statt des Office-Dashboards.

Die Auswahl erfolgt lokal vor dem Serverstart, nicht durch einen
Browserparameter, einen Peer oder ein eingehendes Klingelereignis. Die
Klingelstation lädt Rechnungen, Banking, Mail, Dateiablage und andere
nicht benötigte Funktionen nicht. Eine versteckte Navigation genügt nicht:
Diese Module bekommen weder Routen noch Hintergrundarbeit, und ihre
Office-Daten werden nicht geladen. Der Klingelbetrieb erhält ein eigenes
lokales Zustandsverzeichnis; Profilwechsel importiert keine Daten.

## Startvorschau testen

```sh
python3 -m tools.launcher start --server-profile intercom --station-port 8080
```

Danach auf demselben Rechner `http://127.0.0.1:8080` öffnen. Diese
Vorschau enthält keine Einstellungen oder privaten Daten und kann
keinen Ruf auslösen. Sie startet auf Loopback, ohne Office-Daten,
Office-Anmeldung, Office-Routen oder Hintergrunddienste zu öffnen.
Der Vollserver bleibt beim Start ohne Profiloption unverändert.

Unter Linux kann ein eigenes unprivilegiertes Stationskonto den
vorhandenen [Etagenempfänger](../examples/intercom/STANDALONE.md)
zusammen mit der Vorschau starten. Der Empfänger ist im Python-Wheel
enthalten; ein vollständiges Projektverzeichnis ist nicht nötig:

```sh
python3 -m tools.launcher start --server-profile intercom \
  --station-config /absoluter/pfad/floor.toml
```

Die private TOML-Datei muss dem Stationskonto gehören und darf für
andere nicht lesbar sein. Sie bestimmt die gebundene Adresse, den Port
und die bereits gekoppelte Gegenstelle für den Rufempfang. Die
Weboberfläche bleibt auf Loopback und zeigt weder Konfiguration noch
Rufdaten. Nach „Status neu laden“ unterscheidet sie eine reine Vorschau,
einen noch startenden oder auf die Adresse wartenden Empfänger und einen
bereiten Empfänger. „Bereit“ bestätigt den Empfangsdienst, nicht Kamera
oder Ton. Der Empfänger beendet sich mit dem Profil. Den separaten
Empfängerdienst nicht gleichzeitig am selben Port starten. Ein
vorkonfiguriertes Debian-Image und ein physischer Test von WLAN und Ton
stehen noch aus.

### Geprüftes Python-Paket aus dem PR

Im blockierenden Python-3.14-Lauf liegt nach erfolgreicher Prüfung das
Testartefakt `simpleoffice-intercom-profile-test` mit dem tatsächlich
geprüften SimpleOffice-Wheel, der optionalen Systemd-Unit und
`SHA256SUMS`. Es ist kein Release und kein SD-Image. Nach Entpacken zuerst
`sha256sum --check SHA256SUMS` ausführen, dann das Wheel in eine separate
Testumgebung installieren. Die Python-Abhängigkeiten und lokale
Stationskonfiguration sind nicht im Artefakt enthalten. Die
Installation verändert keine vorhandene SimpleOffice-Instanz, wenn
eine separate Testumgebung verwendet wird.

### Optionaler Start beim Debian-Systemboot

Die [Systemd-Einheit](../packaging/simpleoffice-intercom.service) ist
eine Vorlage für eine dedizierte Etagenstation. Sie braucht keinen
Desktop-Login und startet nur das Klingelprofil. Eine Installation des
normalen Office-Servers aktiviert diese Einheit nicht.

Für eine bewusst eingerichtete Teststation zuerst das unprivilegierte
Systemkonto und die Gruppe `simpleoffice-intercom` anlegen. Das geprüfte
Wheel und seine Laufzeitabhängigkeiten gehören in eine vom Administrator
verwaltete Umgebung unter `/opt/simpleoffice-intercom/venv`. Die private
Konfiguration liegt unter `/etc/simpleoffice-intercom/floor.toml`, gehört
dem Stationskonto (Modus `0600`) und setzt `state-dir` auf
`/var/lib/simpleoffice-intercom`. Zertifikate, Schlüssel und Klangdatei
liegen außerhalb von Benutzer-Home-Verzeichnissen; Zugriff nur für das
Stationskonto. Die Unit vergibt keine zusätzlichen Audiorechte.

Der Administrator kann die geprüfte Einheit nach der Einrichtung nach
`/etc/systemd/system/` übernehmen und mit
`systemctl enable --now simpleoffice-intercom.service` ausdrücklich
aktivieren. Nicht gleichzeitig die separate Empfänger-Unit starten.
Der Status „aktiv“ allein reicht nicht: Im Journal muss „Station bereit.“
stehen, anschließend einen frischen Klingeldruck prüfen. Fehlende
Konfiguration stoppt das Profil; verspätete Zuteilung der bereits
konfigurierten IP lässt den Empfänger warten. Beendet sich der Empfänger
unerwartet, stoppt auch das Klingelprofil mit einem Fehlerstatus. So kann
Systemd seine begrenzten Neustartversuche anwenden. Das Service-Layout wurde
statisch geprüft, nicht auf einem Pi installiert oder beim Boot getestet.
Die Netztests laufen ohne Audio. Für die Geräteabnahme den hörbaren Ton
unter genau diesem Dienstkonto ohne Desktop-Anmeldung prüfen. Ein
funktionierender USB-Ausgang ist als erstes Testgerät geeignet; den
Raumlautsprecher anschließend separat prüfen. Ein Ton aus einem anderen
Benutzerkonto oder eine Rufquittung beweist diesen Audioweg nicht.

## Lokal zuerst

Die direkte Zustellung und der lokale Ton bleiben auch ohne Internet,
Föderationspartner oder laufende Office-Weboberfläche nutzbar, sofern
zwischen den gekoppelten Stationen ein lokaler Netzpfad besteht. Dafür
bleibt der bereits getestete Tür-/Etagen-Kern erhalten. Nach
Wiederverbindung erzeugt ein alter Ruf keinen neuen Ton.

Das optionale Mesh ist Transport. Eine bereits vorhandene Etagenstation
kann weiterleiten, aber Weiterleitung erteilt keine Rollen und macht
Rufe oder Medien nicht lesbar. Einrichtungsfreigabe und laufender
Netzpfad sind getrennt. Ob das vorhandene Pi-WLAN tatsächlich geeignet
ist, ist am konkreten Board und Debian-Image zu prüfen.

## Abnahme auf dem Pi: erst WLAN, dann Mesh

Verwende einen eigenen Test-AP, synthetische Stationsidentitäten und
einen separaten Debian-Pi. Keine vorhandene Routerkonfiguration ändern.
Das installierte Abbild und die Boardrevision notieren. Für die spätere
Fehlersuche Kernel (`uname -r`), installierte Netzwerk- und
Firmwarepakete sowie die tatsächlich geladene WLAN-Firmware festhalten.
Keine WLAN-Schlüssel, Zugangsdaten oder privaten Protokolle veröffentlichen.

| Fall | Vorgehen und erwartetes Ergebnis |
| --- | --- |
| WLAN-Client ohne Login | Ohne Desktop-Anmeldung und ohne gleichzeitigen Hotspot je einmal mit WPA2 und WPA2/WPA3-Übergangsmodus starten. WLAN-Anmeldung, IP-Zuteilung und echte authentifizierte Rufquittung getrennt prüfen. |
| Ausfall, gleiche Adresse | Für den ersten Versuch der Etage im Testnetz eine stabile private Adresse geben. Diese erst 75 Sekunden nach Start verfügbar machen. Der Sender darf alte Rufe nicht nachträglich abspielen. Der nächste frische Druck muss genau einen lokalen Ton auslösen. |
| Wegwechsel, neue Adresse | Dieselbe Etage im Testnetz mit einer anderen Adresse starten. Die alte Konfiguration darf weder einen Ruf an einen Fremden zustellen noch automatisch ein neues Ziel übernehmen. Anschließend die Zieladresse im Prüfstand ausdrücklich ändern; Zertifikatsname, Fingerabdruck und Zustand bleiben dieselben. Automatische Adressnachführung ist noch nicht implementiert. |
| Mesh, danach getrennt | Erst nach erfolgreichen Client-Tests den direkten Funkpfad absichtlich entfernen und mit vorhandener Etagenstation als Weiterleitungsweg prüfen. Ausfall und Wechsel des Pfads getrennt messen; keine neue Kopplungsfreigabe durch Weiterleitung. |

Client-Kompatibilität nicht aus Hotspot-Funktion ableiten. Die
[Pi-Fehlermeldung zum WPA2/WPA3-Übergangsmodus](https://github.com/raspberrypi/linux/issues/7634)
betrifft einen Raspberry-Pi-OS-Paketstand, nicht automatisch das native
Debian-Abbild. Der heutige Empfänger wartet nur auf die konfigurierte
Adresse. Die TLS-Identität hängt nicht an dieser Adresse. Die obigen
Fälle sind Abnahmekriterien, keine bereits verifizierten Geräteergebnisse.

## Optionale Föderation und Kamera

Die Station meldet nur ausdrücklich implementierte Klingelfähigkeiten
über die vorhandene Föderationsidentität, keine Office-Fähigkeiten.
Erst Kopplung und ausdrückliche Freigabe erlauben klar definierte
Klingelereignisse oder freigegebene Einstellungen. Veraltete Signale
dürfen beim Aufholen niemals Aktionen auslösen. Keine automatische
Weiterleitung durch bloße Mitgliedschaft im Funknetz. Etagenprotokolle,
Fotos, Geräteschlüssel, WLAN-Zugangsdaten und Kamerazugangsdaten sind
kein Teil des Grundabgleichs. Die Admin-Konfiguration erhält keinen
Leseschlüssel einer Etage. ONVIF-Kameras bleiben optional.

## Erste Abnahme im selben Projekt

1. Einen kleinen Startpfad für das Klingelprofil **vor** der
   Modulregistrierung bereitstellen. Das aktuelle `app/__init__.py`
   registriert die Office-Blueprints direkt. Deshalb darf der Startpfad
   nicht erst den vollständigen Flask-Server importieren und dann nur
   Links oder einzelne URLs ausblenden.
2. Gemeinsame, dafür isoliert ladbare App-Bausteine für Anmeldung,
   lokale Konfiguration und die einfache Startansicht einsetzen.
   Anmeldung und Rollenprüfung beibehalten. Direktzugriff auf
   Rechnungen und mehrere weitere Office-Endpunkte muss scheitern.
   Vollserver separat unverändert prüfen.
3. Den vorhandenen Klingelpfad mit zwei lokalen Prozessen testen.
   Vollserver und Internet sind aus. Ein Netzausfall lässt den alten Ruf
   nicht nachträglich klingeln. Standalone-Start ohne ONVIF oder
   eingerichtete Föderation ist Pflicht.
4. Erst danach zwei ausdrücklich gekoppelte Instanzen auf eine eng
   begrenzte Klingel-Ereignisfreigabe prüfen, inklusive Widerruf, Ablauf,
   Wiederholung und getrennter Etagen. Mesh-Hardwaretest separat mit
   vorhandenen Etagenstationen, nicht als Ersatz für die App-Tests.

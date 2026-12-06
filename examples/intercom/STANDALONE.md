# Eigenständige Türsprechanlage

- Die Türstation nimmt den Taster an. Die gekoppelte Etagenstation erzeugt den
  Klingelton selbst aus einer lokalen Audiodatei. Router, falls vorhanden, ist
  nur Netzweg. SimpleOffice4Me, Cloud oder eine Kamera sind keine Voraussetzung
  für den Betrieb. Der Einrichtungs-Master sitzt auf einer der Stationen und
  nimmt neue Geräte auf; später ist er für Rufe nicht erforderlich, soweit
  zwischen den Stationen weiterhin ein Netzweg besteht.
- Für Gegensprechen am Pi zuerst USB-Audio und eine Sprechtaste vorsehen.
  Sprechkanal nur für die berechtigten Stationen des aktuellen Rufs und nur
  nach ausdrücklicher Bedienung öffnen. Kein Kameramikrofon voraussetzen.
  Die aktuelle Vorschau hat noch keinen Gegensprechkanal und keinen echten
  Lautsprechertest.
- Eine manuell ausgewählte ONVIF-Kamera ist ein optionaler, separater Eingang.
  Profile T bevorzugen; unterstütztes Medienprofil prüfen, Erstbild über
  GetSnapshotUri, Livebild über GetStreamUri. Ein autorisiertes Kameraziel,
  kein offener Verwaltungsdienst, kein unverschlüsseltes Herabstufen als
  Reaktion auf einen Fehler. Kameraton standardmäßig nicht mitverwenden.
  Foto und Livebild folgen den Etagenfreigaben. Die Kamera bekommt ein
  eigenes Zeitlimit; nicht auf einen Bildabruf warten, bevor es klingelt.
  Ohne Kamera zeigt das Display Bild nicht verfügbar; Klingeln und
  Gegensprechen bleiben getrennt. ONVIF-Zugriff ist noch nicht implementiert.
- Der Debian-13-ARM64-Container prüft zusätzlich den quittierten Klingelruf
  bis zu echtem `aplay` und einer privaten virtuellen ALSA-Dateiausgabe.
  Dabei wird kein Lautsprechergerät geöffnet; ein Hörtest bleibt separat.
- Lokaler Prüfstand: ohne Kamera mit synthetischer WAV-Datei; mit blockiertem
  Bildanbieter; Audioadapterfehler getrennt vom akzeptierten Ruf. Keine
  Verbindung zu einer echten Kamera und keine Änderungen am Netz.

Die Empfangsquittung wartet nicht auf den Ton. Die lokale Ausgabe meldet
separat ausstehend, abgespielt, nicht verfügbar oder belegt. Bei einem
hängenden Adapter wird kein späterer Ton in eine Warteschlange gelegt.
## Lokalen USB-Lautsprecher prüfen

Unter Debian stellt `alsa-utils` das Wiedergabeprogramm bereit. Mit
`aplay -l` die Kartenkennung und Gerätenummer des gewünschten Ausgangs
ermitteln. Dann diesen Test als Benutzer der Etagenstation ausführen,
möglichst ohne angemeldete Desktop-Sitzung:

```sh
python3 examples/intercom/alsa_chime.py 'plughw:CARD=USB,DEV=0' /pfad/zur/klingel.wav
```

`USB` ist ein Beispiel und muss zur tatsächlichen ALSA-Karte passen. Erlaubt
sind ausdrücklich benannte Hardwareausgänge (`hw:` oder `plughw:`), keine
automatische Ersatzkarte. Der Adapter lädt eine lokale PCM-WAV-Datei mit
maximal drei Sekunden (Mono/Stereo, 8/16 Bit, 8–48 kHz) in den Speicher.
Der Python-Empfänger kann den Adapter als `play_tone` übergeben. Weder der
Gerätename noch die Datei stammen aus einem Ruf oder Kameraplan. Ein fehlender
oder blockierter Ausgang macht nur den Ton unverfügbar: Der Ruf bleibt
quittiert. Der Wiedergabeprozess wird nach vier Sekunden abgebrochen, ohne
dass spätere Töne nachlaufen.

Beim ersten fehlgeschlagenen Abspielen meldet der Etagenprozess
„Klingelton: lokale Ausgabe nicht verfügbar. ALSA-Gerät prüfen.“ auf stderr
(bei systemd im Journal). Wiederholte Fehler erzeugen keine weiteren Meldungen,
bis ein neuer Ton vom Adapter erfolgreich abgespielt wurde. Der Ruf bleibt
quittiert. Die Meldungen enthalten keine Gerätekennungen, Pfade oder Rufdaten.
Die Tests führen ein synthetisches Ersatzprogramm aus. Ein hörbarer
Kaltstarttest mit USB-Audio am Pi, Dienststart und Gegensprechen stehen aus.

## Kameraplan an der Station übernehmen

Der lokale `CameraConfigStore` nimmt den JSON-Export aus Lokale Extras
([App-Entwurf](https://github.com/JensKapitza/SimpleOffice4Me/pull/1408)) entgegen.
Die Station braucht dafür ein eigenes, privates Verzeichnis. Die Vorschau zeigt
bisherige und vorgeschlagene Einstellungen. Erst nach ausdrücklicher lokaler
Freigabe schreibt `confirm` die Kamera in eine separate Datenbank. Hat sich
die Einstellung inzwischen geändert, auch wenn sie danach wieder zurückgesetzt
wurde, ist eine neue Vorschau nötig. Der Plan enthält keine Zugangsdaten und
weder Vorschau noch Freigabe kontaktieren eine Kamera. Die Bedienoberfläche an
der Station und der Abruf von Kamerabildern sind noch nicht angeschlossen.

Auf dem Debian-Prüfstand klappt die lokale Übernahme auch ohne App-Verbindung.
Als Benutzer der Station einmal ein privates Verzeichnis anlegen und den
heruntergeladenen Plan in der Vorschau prüfen:

```sh
mkdir -m 700 "$HOME/klingel-station"
python3 examples/intercom/import_camera_plan.py haustuer "$HOME/klingel-station" onvif-camera-setup.json
```

Stimmt die Anzeige, denselben Befehl mit `--uebernehmen` starten und die
angezeigte Stationskennung eintippen. Die Bestätigung über eine Pipe wird
abgelehnt. `haustuer` muss der bereits vergebenen Kennung
der Station und der Kennung im Plan entsprechen. Das Werkzeug ist noch keine
Touch-Oberfläche und testet weder Bildquelle noch Zugangsdaten.

Der Empfangsbaustein `StationReceiver` verarbeitet einen Ruf auf einer
bestehenden beidseitig authentifizierten TLS-Verbindung. Bevor er den Ruf
annimmt, prüft er das hinterlegte Gerätezertifikat und die lokale
Tastenzuordnung zur eigenen Etage. Ein wiederholter Ruf erhält dieselbe
Quittung ohne zweiten Ton. Listener, Peer-Suche und WLAN-Routing sind
dadurch noch nicht eingerichtet. Die Tests erzeugen lokale Testzertifikate
und verwenden verbundene lokale Sockets.

### Klingelempfang als eigenständigen Prozess starten

`run_station.py --help` zeigt alle Optionen. Für eine bereits manuell
gekoppelte Tür benötigt der Start die Stations-Zertifikatsdateien, die
lokale CA, den SHA-256-Fingerabdruck des Türzertifikats, die Tür- und
Etagenkennung sowie ein privates Verzeichnis pro Etage. Ein Beispiel für
einen lokalen Netztest ohne Lautsprecher:

```sh
python3 examples/intercom/run_station.py --port 4740 \
  --ca ca.pem --cert etage.pem --key etage.key --door-fingerprint FINGERABDRUCK_IN_KLEINSCHRIFT \
  --state-dir "$HOME/klingel-station" --installation haus --floor etage1 \
  --door haustuer --input ring --without-audio
```

Der Dienst bindet standardmäßig nur an Loopback. Für die eigene Anlage
kann eine einzelne private IPv4-Adresse explizit mit `--bind` angegeben
werden. Für den Klingelton `--without-audio` weglassen und `--pcm` sowie
`--wav` setzen. Die Tests starten den echten Prozess ohne Kamera und ohne
Audiohardware. Sie bestätigen einen Ruf und dieselbe Quittung nach Neustart.
Das ist kein Autostart- oder Installationspaket und richtet weder WLAN noch
die automatische Gerätekopplung ein.

Auf der Türseite zeigt `send_door_ring.py --help` die passenden Optionen.
Der Türprozess nutzt seine eigenen Zertifikatsdateien und den Namen und
SHA-256-Fingerabdruck des gekoppelten Etagenzertifikats. Für dieselbe Tür
und Taste ein separates privates Zustandsverzeichnis nutzen. Mit denselben
Optionen einmal `init` ausführen; das richtet nur den lokalen Ausgang
ein. `ring` speichert und sendet einen neuen Ruf. Bleibt die Quittung aus,
sendet `retry` bei Bedarf ausdrücklich denselben offenen Ruf erneut.
Ein neuer Ruf überschreibt den offenen nicht. Kein automatischer Versand
bei Rückkehr des Netzes. Der Test startet beide echten Programme auf
Loopback ohne SimpleOffice, Kamera oder Audiogerät.

### Einstellungen einmal ablegen

Kopiere [die Vorlage für die Etage](floor.example.toml) und
[die Vorlage für die Tür](door.example.toml) jeweils in ein eigenes
privates Verzeichnis. Trage dort einmal die Werte der vorhandenen
Kopplung ein. Speichere die Einstellung mit Dateirechten `0600`; das
jeweilige `state`-Unterverzeichnis braucht `0700`. Relative Pfade in der
Datei sind relativ zur Datei, nicht zum Startordner. Die Vorlagen enthalten
keine privaten Schlüssel, sondern nur Dateinamen.

```sh
python3 examples/intercom/run_station.py --config /pfad/zur/etage.toml --check-config
python3 examples/intercom/run_station.py --config /pfad/zur/etage.toml
python3 examples/intercom/send_door_ring.py check-config --config /pfad/zur/tuer.toml
python3 examples/intercom/send_door_ring.py init --config /pfad/zur/tuer.toml
python3 examples/intercom/send_door_ring.py ring --config /pfad/zur/tuer.toml
```

`--check-config` ist der erste Schritt für die Etage. Er prüft die lokale
Konfiguration, Zertifikatsdateien und gegebenenfalls das WAV-Format. Er
öffnet keinen Port, spielt keinen Ton und legt keine Rufdatenbank an.
Er bestätigt weder die Verfügbarkeit des Ports oder des Lautsprechers
noch die Verbindung zur Tür.

An der Tür prüft `check-config` lokal das private Verzeichnis, CA, Zertifikat
und passenden privaten Schlüssel. Es prüft weder die Erreichbarkeit noch
das Zertifikat der Etage und legt keine Rufdatenbank an. Der Türsender
benötigt einen unverschlüsselten privaten Schlüssel in einem nur für den
Dienstbenutzer zugänglichen Verzeichnis. Auch `init` prüft diese lokalen
Dateien, bevor es den Ausgang anlegt. `init` nur einmal für eine neue
Kopplung ausführen. Beim Wiederholen eines
ausstehenden Rufs `retry` statt `ring` verwenden. Die App muss nicht laufen.

### Optionaler Klingeltaster am Tür-Pi

Debian Trixie stellt die optionalen [libgpiod-2-Python-Bindungen](https://packages.debian.org/trixie/python/python3-libgpiod)
als Paket `python3-libgpiod` bereit. Verwende dann Debians System-Python.
Trage in der privaten Tür-TOML `gpio-chip` und `gpio-line` ein.
Die GPIO-Leitung anhand des Boards und `gpioinfo` prüfen: Der Offset
ist keine physische Stecker-Pinnummer und die Chipnummer ist modellabhängig.
Der Dienstbenutzer braucht begrenzten Zugriff auf den ausgewählten Chip.
Nur ein potentialfreier Taster am 3,3-V-GPIO und Masse; niemals eine vorhandene
versorgte Klingelleitung, Fremdspannung oder Netzspannung damit verbinden.
Der Taster wird als Eingang mit internem Pull-up gelesen, ohne Ausgänge zu treiben.

```sh
/usr/bin/python3 examples/intercom/send_door_ring.py watch --config /pfad/zur/tuer.toml
```

Der bereits eingerichtete Ausgang wird wiederverwendet. Ein beim Start
gehaltener Taster löst nichts aus; nach stabilem Loslassen und erneutem
Drücken wird ein Ruf gesendet. Kontaktprellen und Halten senden nicht
mehrfach. Ein während der Übertragung verpasster Druck wird nicht nachgeholt.
Bei ausgebliebener Bestätigung bleibt der Ruf zunächst offen. Erst der nächste
Tastendruck klärt den alten Ruf still mit der gekoppelten Etage: War er schon
gebucht, wird er nicht wiederholt; kam er nie an, wird seine Nummer verworfen.
Dann klingelt nur der neue Druck. Kehrt die Verbindung ohne Tastendruck
zurück, passiert nichts. Nach vier Sekunden startet der Türsender keinen
verspäteten Versand für den neuen Tastendruck. Klappt der Abgleich nicht,
bleibt der alte Ruf offen und es klingelt nichts. Dafür müssen beide
Stationen aus diesem Paket stammen. `retry` bleibt ein manueller Befehl für
den separaten Terminal-Test und kann einen noch nicht angekommenen Ruf
ausliefern; im laufenden GPIO-Betrieb ist er nicht nötig. Der GPIO-Treiber
wurde ohne physisches Board simuliert; Anschluss, Zugriffsrechte und Pegel
am Gerät bleiben zu prüfen.

### Etagenempfänger nach Neustart starten

Die [systemd-Benutzereinheit](simpleoffice-intercom-floor.service) ist
optional. Sie startet nur den bereits eingerichteten Etagenempfänger,
nie den Türsender oder einen ausstehenden Ruf. Kein Root-Dienst.
Lege die Python-Module des Prüfstands unter
`~/.local/share/simpleoffice-intercom/`, die private Konfiguration unter
`~/.config/simpleoffice-intercom/floor.toml` und die Einheit unter
`~/.config/systemd/user/simpleoffice-intercom-floor.service` ab. Verwende
absolute Zertifikats- und Zustandsverzeichnis-Pfade oder solche relativ zur
Konfigurationsdatei. Prüfe den Start zunächst unter dem Stationskonto mit
`systemctl --user daemon-reload` und erst dann
`systemctl --user enable --now simpleoffice-intercom-floor.service`.

Für Start ohne Desktop-Anmeldung muss der Benutzer-Dienstmanager bereits
beim Boot starten. Auf einem dafür vorgesehenen Debian-Gerät kann der
Betreiber das für genau das Stationskonto mit `loginctl enable-linger`
freigeben. Die Einheit installiert keine Komponenten, erzeugt keine
Zertifikate und ändert keine Audiorechte. Teste den in der TOML gewählten
ALSA-Ausgang vor der Inbetriebnahme unter genau diesem Stationskonto,
nicht als Root und nicht aus einer anderen Desktop-Sitzung:

```sh
sudo -u simpleoffice-intercom -- /usr/bin/python3 -E /pfad/zu/alsa_chime.py \
  'plughw:CARD=USB,DEV=0' /pfad/zur/klingel.wav
```

Der Befehl spielt einmal den angegebenen lokalen Ton. Ersetze Beispielkonto,
Gerät und Pfade durch die tatsächlichen Werte. Der Ausgang muss auch
nach einem Start ohne Login für das Stationskonto zugänglich sein. Wenn
ein Geräte-ACL nötig ist, nur den gewählten Ausgang freigeben. Die Gruppe
`audio` erlaubt systemweit mehr als diesen einzelnen Ausgang und ist nur
eine bewusste Option auf einer dedizierten, vertrauenswürdigen Station.
Keinen Ton als Root abspielen und keine globalen Schreibrechte auf
`/dev/snd` vergeben. Nach einer Änderung der Gruppenrechte den
Benutzer-Dienstmanager neu starten, damit er die neue Gruppe übernimmt.

Kontrolliere im Journal, dass „Station bereit.“ erscheint. Nach einem laufenden Prozess allein ist der
Port noch nicht als bereit bestätigt. Fehlt beim Boot nur die konfigurierte
IP-Adresse, bleibt der Empfänger aktiv und versucht exakt diese Adresse
alle fünf Sekunden erneut. Er öffnet keinen Ersatz-Port und bindet nicht
an alle Schnittstellen. Bei einem belegten Port oder ungültiger
Konfiguration meldet er weiterhin einen Fehler. Beim Warten werden keine
Rufe gespeichert oder abgespielt.

Geräteabnahme: Debian ohne Anmeldung und ohne Office-Hauptserver starten,
die konfigurierte Adresse erst nach 75 Sekunden bereitstellen und danach
prüfen, dass ein frischer Tastendruck genau einen lokalen Ton auslöst.
Ohne frischen Druck muss der Empfänger stumm bleiben. Der Ablauf mit
verspäteter Adresse wurde im Prozessprüfstand ausgeführt. In einer
isolierten Debian-x64-VM startete die fertig eingerichtete Benutzereinheit
nach sauberem Herunterfahren und erneutem Start ohne Anmeldung. Ein alter
Ruf blieb stumm; ein neuer Ruf ergab genau einen virtuellen ALSA-Ton.
Ein ungeplanter Stromausfall oder ein Pi-Start mit WLAN und USB-Audio
wurde damit nicht geprüft.

### Prüfstand als ZIP laden

Im PR-Workflow **Standalone intercom test bundle** enthält das Artefakt
`simpleoffice-intercom-test` genau die benötigten Laufzeitdateien,
Vorlagen und den Selbsttest, dazu Lizenz und Prüfsumme. Es enthält keine Geräteidentitäten,
Zertifikate, Schlüssel, Zustandsdaten oder aufgezeichneten Inhalte. Prüfe
`sha256sum --check SHA256SUMS`, entpacke anschließend
`simpleoffice-intercom.zip` und arbeite aus dem entpackten Ordner wie oben
beschrieben. Python 3.11 oder neuer genügt für den Netzprüfstand; für
hörbaren Ton ist ein eingerichteter ALSA-Ausgang nötig. Das ZIP ist kein
SD-Image und verändert beim Entpacken weder Dienste noch Netzwerke.

Aus dem entpackten Test-ZIP kannst du **ohne eigene Schlüssel, Kamera oder
Kopplung** einen lokalen Selbsttest starten:

```sh
python3 examples/intercom/test_run_station.py -v
```

Der Befehl braucht Python und das Debian-Paket `openssl`. Er erstellt
kurzlebige Testzertifikate im temporären Verzeichnis, startet Sender und
Empfänger ausschließlich auf der lokalen Loopback-Adresse und prüft
Ruf, Quittung, Wiederholung und Neustart. Danach werden Testprozesse und
temporäre Dateien entfernt. Der Test aktiviert keinen Dienst, verwendet
keinen Lautsprecher und koppelt keine echten Geräte.

Mit `python3 examples/intercom/send_door_ring.py status --config /pfad/zur/tuer.toml`
siehst du, ob noch ein Ruf auf Bestätigung wartet. Der Status liest nur den
lokalen Ausgang. Er sendet nichts, auch wenn die Etage inzwischen wieder
online ist, und legt keinen neuen Ausgang an.

### Pi-Türstation: CSI-Kamera einzeln prüfen

Wenn `/usr/bin/rpicam-still` für die Kamera lokal installiert und unter dem
vorgesehenen Stationskonto zugänglich ist, prüft
`python3 examples/intercom/csi_snapshot.py` ein einzelnes JPEG (640 × 480).
Das Werkzeug startet keine Vorschau, speichert kein Bild, sendet nichts und
beendet eine hängende Kameraaufnahme nach spätestens vier Sekunden
Prozessbudget. Bei Fehler endet es mit Exitcode 1. Der Aufruf ist ausschließlich
lokal und hat keine Wirkung auf den laufenden Klingelprozess.

Diese Prüfung belegt weder die Unterstützung eines bestimmten Pi-Modells im
Debian-Image noch eine Übertragung. Die verschlüsselte Übertragung, Anzeige
an der berechtigten Etage und ein Test auf einem echten Pi stehen separat aus.
Siehe die [Raspberry-Pi-Kameradokumentation](https://www.raspberrypi.com/documentation/accessories/camera-software.html)
für die zum Board und Kameramodul passende Installation.

Für **natives Debian 13**, wenn `rpicam-still` fehlt, steht ein bewusst
ausgewählter libcamera-Weg zur Verfügung. Benötigt werden
`libcamera-tools`, `libcamera-ipa`, `gstreamer1.0-tools`,
`gstreamer1.0-libcamera`, `gstreamer1.0-plugins-base`
und `gstreamer1.0-plugins-good`. Mit `cam -l` unter dem Stationskonto die
Kamera-ID auflisten. Die ID aus der Liste verwenden, keine Pipeline oder
URL. Beispiel:

```sh
python3 examples/intercom/csi_snapshot.py --camera-backend debian-libcamera \
  --camera-id /base/pfad/zur/eigenen/kamera
```

Für den Klingelbetrieb zusätzlich zum Bildport in der privaten **Tür**-TOML:

```toml
camera-backend = "debian-libcamera"
camera-id = "/base/pfad/zur/eigenen/kamera"
```

Das GStreamer-Verfahren begrenzt die Aufnahme wie der rpicam-Weg auf
vier Sekunden, speichert kein Bild und wechselt nicht auf eine andere Kamera.
Das Debian-ARM64-Softwarefixture prüft Plugin und JPEG-Encoding mit einer
künstlichen Quelle; Kernel, CSI-Sensor, erste Aufnahmezeit und den
spezifischen Pi bestätigt nur ein Test am Gerät.

Hat die Türstation keinen CSI-Anschluss (etwa Zero bis Rev. 1.2), kann eine
UVC-USB-Kamera anstelle der CSI-Kamera ausdrücklich ausgewählt werden.
Einen stabilen Videopfad aus `/dev/v4l/by-id/` oder
`/dev/v4l/by-path/` mit Endung `-video-index0` verwenden. Die Kamera
muss ein Rohbild in 640 × 480 anbieten. Kein automatischer Wechsel auf
`/dev/video0` oder ein anderes Gerät. Beispiel in der privaten Tür-TOML:

```toml
camera-backend = "debian-uvc"
camera-id = "/dev/v4l/by-id/usb-Beispiel-Kamera-video-index0"
```

Der lokale Prüfbefehl `python3 examples/intercom/csi_snapshot.py` nimmt
denselben Backend-Namen und Gerätepfad per `--camera-backend` und
`--camera-id`. Das Bild bleibt im Speicher. Wenn USB-WLAN und Webcam
dieselbe OTG-Buchse nutzen, einen passenden, bei Bedarf aktiv versorgten
Hub verwenden. Echte Webcam und ARMv6-Gerät separat testen.

### Uhrzeit nach Stromausfall

Ein Pi ohne gepufferte Uhr kann bereits eine IP-Adresse haben und dennoch
ein frisches Gegenstellen-Zertifikat als noch nicht gültig ablehnen. Bei
einem entsprechenden TLS-Fehler nennt das lokale Protokoll die Uhrzeit als
Prüfpunkt. Prüfe beide Stationen. Nutze als Zeitquelle eine bewusst
eingerichtete vertrauenswürdige LAN-Zeitquelle oder eine gepufferte Uhr,
wenn die Anlage kein Internet hat. Ist die Uhrzeit korrekt und das
Zertifikat tatsächlich abgelaufen, erneuere die Kopplung. Die Prüfung
bleibt aktiv. Nach Korrektur neu klingeln: Ein GPIO-Tastendruck prüft
den alten Stand leise und sendet dann einen frischen Ruf.

Der automatisierte Test verwendet eine Gegenstelle mit einem erst später
gültigen Testzertifikat. Die TLS-Verbindung scheitert, der ausstehende Ruf
bleibt unverändert und die Etage verbucht nichts. Sobald die bekannte,
gültige Testgegenstelle wieder erreichbar ist, wird der Ruf genau einmal
bestätigt. Das ist kein Test der Uhrzeitversorgung auf echter Pi-Hardware.

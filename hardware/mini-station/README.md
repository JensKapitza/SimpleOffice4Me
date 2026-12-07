# SimpleOffice Mini-Station auf nativem Debian

Der Entwurf setzt auf Debian Cloud Images für Raspberry Pi, nicht Raspberry Pi
OS. Die vorhandene Bootpartition und Firmware werden nicht ersetzt. Im Debian-
Dateisystem werden der unprivilegierte SimpleOffice-Bereitschaftsdienst und
Cockpit aus den Debian-Paketquellen installiert. Der generische Build enthält weder WLAN-Zugangsdaten
noch Anmeldedaten, Kopplungscodes oder kundenspezifische Stationseinstellungen.

| Ziel | Basis-Kandidat | Noch nicht belegt |
| --- | --- | --- |
| Zero 2 W, Pi 3 | Debian 13 (Trixie), ARM64, Raspberry-Pi-Cloud-Image | Board-Boot, WLAN, Kamera/USB, Ausstattung je Revision |
| Pi 5 | Debian 14 (Forky), ARM64, ausdrückliche Test-Vorschau | Board-Boot, EEPROM, Hardware und Produktionseignung |
| x64 PC / VM | Debian 13 (Trixie), generisches amd64-Cloud-Abbild, `trixie-amd64-test` | Reale PCs, USB und WLAN |
| Pi 1 B, originaler Zero/Zero W | Debian 13 (Trixie), armel, Userspace-Test und direkter QEMU-Kerneltest; kein SD-Abbild | Firmware, Kernel-Boot, Updates, Performance und reale Geräte |
| Displays und USB-Hubs | optionale Hardwareprofile | spezifische SPI-/HDMI-/USB-Treiber und analoge Konverter; S-Video nicht mit Composite gleichsetzen |

Der lokale Bootstatus nennt `image_profile` und `image_model_match`.
`target` heißt nur, dass die erkannte Boardbezeichnung zum vorgesehenen
Image-Profil passt; es ist kein Nachweis eines Kernel-Boots, realer Hardware
oder erfolgter Kopplung. `different` kennzeichnet ein anderes bekanntes Board,
`unknown` eine unbekannte Bezeichnung oder fehlende/ungültige Image-Metadaten.
Die ARM-Userspace-Prüfung nutzt passend zum Image ein synthetisches Pi-Modell
und prüft zusätzlich die Gegenprobe mit einem ursprünglichen Zero W.

[Debian Raspberry Pi Images](https://raspi.debian.net/) und
[Debians Hardwareübersicht](https://wiki.debian.org/RaspberryPi).
[Debian 13: armel-Grenzen](https://www.debian.org/releases/trixie/release-notes/issues.en.html).
[Debian-Paketquellen](https://sources.debian.org/); die ursprünglichen
Paket- und Firmware-Lizenzhinweise bleiben auf dem Image erhalten.

## CI und lokale Checks

```bash
cd hardware/mini-station
bash -n build_image.sh
python3 -m unittest -v test_stage test_debian_source
```

Auf einem eigenen, isolierten Linux-Buildrechner mit zur Zielplattform passender CPU,
Loop-Geräten, curl und xz, für Pi zusätzlich QEMU ARM64 Linux-user:

```bash
bash hardware/mini-station/build_image.sh trixie-arm64 /tmp/ministation-trixie-output
```

Der Build braucht sudo nur für temporäre Loop-Mounts des selbst erzeugten
Image-Files und den ARM-Chroot, nicht für ein Schreibgerät. Ein vorhandener
Ausgabeordner wird nicht überschrieben. Das Debian-Archiv wird nur vom
offiziellen Debian-URL ausgewählt, im selben Lauf gegen die dortige
Datei SHA512SUMS anhand des exakten Archivnamens geprüft und ohne den Archivpfad als Dateiziel
entpackt. Das Artefakt enthält die Basis-URL, den beobachteten Hash, die
originalen Metadaten samt Debian-Prüfsummenliste und die SHA-256-Prüfsumme des erzeugten Images. Der
aktuelle Daily-Stand kann sich ändern; der Beleg ermöglicht den Vergleich der
Eingaben, nicht einen bitidentischen Neubau ohne dasselbe Basisarchiv.

Der ARM-User-Space-Smoke führt die im Debian-Image installierte
Python-Programmdatei im Chroot unter QEMU aus. Das ist **kein Kernel- oder
Board-Boot**. Ein separater Actions-Job lädt beide entstandenen Artefakte
herunter und prüft Prüfsumme und XZ-Datenstrom erneut.

Der separate Legacy-Job verwendet einen per Digest festgelegten offiziellen
[Debian-Trixie-Container für armel](https://github.com/docker-library/repo-info/blob/master/repos/debian/remote/trixie.md)
nur als CI-Testumgebung. Die Paketphase prüft den signierten Debian-Index,
lädt das armel-Kernelpaket aus der exakten Abhängigkeit von
[`linux-image-rpi`](https://packages.debian.org/trixie/armel/linux-image-rpi)
sowie [`raspi-firmware`](https://packages.debian.org/trixie/raspi-firmware)
aus Debians Bereich `non-free-firmware`. Sie prüft Kerneldatei, die vier
Device Trees für Pi 1 B (beide Revisionen), Zero und Zero W sowie die
benötigten Firmware-Dateien. Paketversionen und SHA-256 stehen im
Jobprotokoll. Die Bootdateien werden nur im temporären Testcontainer
entpackt, weder installiert noch als öffentliche Artefakte hochgeladen.
Danach führt QEMU den bestehenden Bereitschaftsdienst ohne Netzwerk und ohne
root mit `-cpu arm1176` aus. Geprüft werden Soft-Float ARM EABI5 sowie die
lokalen Ergebnisse für synthetische Pi-1-/Zero-/Zero-W-Modellnamen.
Auf einem isolierten Docker-Rechner mit eingerichtetem ARM-binfmt und
`qemu-arm-static` und `qemu-system-arm`:

```bash
bash hardware/mini-station/check_armel_userspace.sh
```

Der direkte Kerneltest startet den geprüften Debian-armel-Kernel mit
dem Zero-Device-Tree auf QEMUs `raspi0`-Modell. Nur die temporäre
Emulator-Kopie deaktiviert den BCM2835-Power-/Watchdog-Knoten, weil beim
Prüfen des Originalknotens in der getesteten QEMU-Version ein Kernel-Panic
auftrat. Die Debian-Paketdateien und die ARM64-Abbilder bleiben unverändert.
Ein kleiner, separater
RAM-Dateisystem-Test muss als Gast-PID 1 die erwartete Kernelversion,
ARMv6, das Zero-Modell und die Emulator-Kennzeichnung bestätigen. Der
Gast führt außerdem mit Debians armel-Python den SimpleOffice-Startcheck
als unprivilegierten Benutzer aus. Er prüft die private Statusdatei ohne
und mit synthetischem Einrichtungsplan. Der Zustand bleibt ungekoppelt;
ein gewählter USB-Scanner ist nur die Konfiguration, keine Hardwareerkennung.
Separat prüft der Gast das signiert bezogene Debian-armel-Paket
[`micropython`](https://packages.debian.org/trixie/micropython).
Er führt unter derselben nicht privilegierten UID eine JSON-Rundreise aus
und bestätigt den Unix-Port. Der bestehende SimpleOffice-Startcheck bleibt
auf CPython. Ein MicroPython-Geräteclient, Pico-/ESP32-Firmware, physische
Geräte und ein universelles Installationspaket sind dadurch nicht getestet.
Die neue gemeinsame Ereignisprüfung führt denselben kleinen,
transportneutralen Taster-/Quittungs-Codec unter CPython und im
MicroPython-Gast aus. Die Nutzdaten enthalten nur lokale Eingangskennung
und Zähler, keine Zieletage, Adresse oder Uhrzeit. Eine Quittung gilt
nur für den passenden ausstehenden Zähler. Ein gerätebezogener Puffer hält
genau ein Ereignis bis zur Quittung fest. Nach einem Neustart kann der Client
dieselben Bytes erneut lesen, wenn der Adapter sie zuvor dauerhaft gespeichert
hat. Der Adapter muss sicheres atomisches Speichern und genau einen Schreiber
pro Kopplung gewährleisten. Fehlender oder beschädigter Zustand startet den
Zähler nicht neu. Ein älterer Sicherungsstand desselben Geräts ist kein
zulässiger Neustart. Die Laufzeit-Fixture simuliert Schreibabbrüche; sie ersetzt
keinen Stromausfalltest auf Flash. Drei getrennte MicroPython-Prozesse testen
im Gast zusätzlich Dateiersetzung, Wiederlesen und Quittung im RAM-Dateisystem.
Das weist keine Haltbarkeit nach Stromverlust nach. Kopplung, Transport und Pico-/ESP32-Firmware
sind noch nicht Teil dieses Tests.

 Der Test hat keine SD-Karte, kein
Netzwerk und keine Raspberry-Pi-Boot-Firmware. Er prüft weder den echten
SD-Startpfad noch systemd, USB, WLAN oder Scanner. Der Legacy-Job
veröffentlicht **kein flashbares Abbild**. Die beiden ARM64-Downloads
sind nicht für den Pi 1 oder ursprünglichen Zero vorgesehen.

## x64-Testimage in einer UEFI-VM

`trixie-amd64-test` nutzt Debians generisches Trixie-Image mit dem
Standardkernel, nicht das Pi-Abbild und nicht den abgespeckten Cloud-Kernel.
`simpleoffice-ministation-trixie-amd64-test.img.xz` ist komprimiert.
Prüfe die mitgelieferte `SHA256SUMS`, entpacke eine Kopie und hänge das
Raw-Abbild als Festplatte an eine **UEFI-VM**. Es ist kein Live-USB-Installer.
Virtualisierer, die nur QCOW2 akzeptieren, können das entpackte Abbild mit
`qemu-img convert -f raw -O qcow2 quelle.img test.qcow2` umwandeln.
Nicht auf eine bestehende PC-Platte schreiben.

Debian Cloud liefert kein allgemein nutzbares Standardpasswort. Unter Linux
mit Python und `genisoimage` kannst du ein getrenntes CIDATA-Abbild für den
ersten SSH-Zugang erstellen. Verwende nur deinen **öffentlichen** Ed25519-Schlüssel:

```sh
python3 hardware/mini-station/prepare_zero_seed.py ./x64-seed --profile amd64 \
  --user so4me-test --public-key "$HOME/.ssh/id_ed25519.pub" --enable-ssh
genisoimage -quiet -o ./x64-seed/cidata.iso -volid CIDATA -J -R \
  ./x64-seed/user-data ./x64-seed/meta-data
```

Hänge die ISO zusätzlich zur Testplatte als schreibgeschütztes Laufwerk an
eine frische VM. Prüfe deinen Gast-Hostschlüssel, bevor du dich als
`so4me-test` in einem privaten Testnetz anmeldest. Das Konto darf
administrieren; Root-Login, SSH-Passwort und Weiterleitung bleiben gesperrt.
Das Seed ist nicht Bestandteil des Downloads. Der private Schlüssel bleibt
auf deinem Rechner.

Die GitHub-Prüfung startet eine vergängliche Kopie der Platte in QEMUs
UEFI-VM **ohne Netzwerkkarte**. Sie prüft den Bereitschaftsbericht, eine
SSH-Anmeldung mit vorab geprüftem Gast-Hostschlüssel und die Ablehnung eines
zweiten Schlüssels am Gast-Loopback. Cockpit wird nur im Test kurz gestartet:
Der HTTPS-Status wird am Gast-Loopback über ein einmaliges, ausdrücklich
vertrautes Testzertifikat geprüft. Danach sind Socket und Port wieder
geschlossen. Ein Cockpit-Login, Netzwerkzugang aus dem LAN und Start auf
einem echten PC sind damit nicht geprüft.
Eine zweite UEFI-VM nutzt ein isoliertes virtuelles Ethernet mit internem
DHCP-Dienst. Das unveränderte Abbild muss ohne statische Konfiguration
eine IPv4-Adresse beziehen; Timerbericht und frisch erzeugter Bericht
müssen IPv4 ohne IPv6 melden, ohne Adressen zu enthalten. Das prüft
virtuelles Ethernet, nicht WLAN-DHCP, Router oder Funkhardware.
[Debian Cloud Images](https://wiki.debian.org/Cloud).

## Cockpit für die Systemverwaltung

Alle erzeugten Abbilder enthalten Cockpit einschließlich Webdienst: Trixie
auf ARM64 und x64, die Forky-ARM64-Vorschau sowie die Varianten mit
Einrichtungsplan oder WLAN-Client-Paketen. Der Build lädt aus den signierten Debian-Quellen und
installiert anschließend ohne Netz in der Image-Partition. Er prüft das
installierte Cockpit-Programm und den maskierten systemd-Socket. Die
Paketversionen und der Ausgangszustand stehen in `cockpit-packages.json`;
`SHA256SUMS` deckt auch diesen Bericht ab. Der armel-Emulatortest bleibt
ein Test ohne veröffentlichbares Systemabbild.

Webzugriff ist anfangs aus. Wer ihn braucht, aktiviert ihn erst am
gestarteten Gerät als Linux-Administrator:

```bash
sudo systemctl unmask cockpit.socket
sudo systemctl enable --now cockpit.socket
```

Danach ist Cockpit über `https://<Stationsadresse>:9090` erreichbar.
Verwende ein bestehendes Linux-Administratorkonto und beschränke den
Zugriff auf das Verwaltungsnetz; keine Portweiterleitung aus dem Internet.
Zertifikat vor der Anmeldung prüfen. Um Webzugriff wieder auszuschalten:
`sudo systemctl disable --now cockpit.socket` und anschließend
`sudo systemctl mask cockpit.socket`. Die Imageprüfung ist kein
Anmelde- oder Bootnachweis auf einem echten Pi. Siehe
[Cockpit-Startdokumentation](https://cockpit-project.org/guide/latest/startup.html).

## Offene Produktintegration

Im aktuellen Prototyp startet nur der lokale Bereitschaftsschritt, der
„unpaired“ ohne WLAN-Verbindung schreibt. Scanner-Agent, Web-Assistent,
SD-Schreiber, WLAN-Übertragung, Einmal-Kopplung, Reset und echte Lagerbuchungen
sind nicht in diesem Stand enthalten. Die endgültige Einrichtung soll ohne
SSH auskommen. Beschrieben wird später nur der ausdrücklich ausgewählte
Datenträger; es gibt hier keine automatische SD-Beschreibung. Keine
physische Boot-, Scanner-, Kamera- oder Displayprüfung erfolgt.

### Lokaler Einrichtungsplan

Optional liest der Bereitschaftsdienst
`/etc/simpleoffice-scanstation/plan.json`. Das Dateiformat ist als gemeinsame
Schnittstelle für den späteren Assistenten gedacht. Beispiel:

```json
{"schema":1,"station_id":"lager-1","scanner":"usb-hid"}
```

`station_id` ist eine lokale Bezeichnung, keine Kopplungs- oder
Benutzerkennung. `scanner` kann `usb-hid` oder `none` sein und bedeutet
nur einen gewünschten Eingang, keinen angeschlossenen oder getesteten Scanner.
Kennwörter, WLAN-Daten, unbekannte oder doppelte Felder werden zurückgewiesen.
Eine fehlende oder ungültige Datei lässt die Station ungekoppelt und ohne
Netzwerkanmeldung. Ein gültiger Plan ebenfalls. Er bereitet ausschließlich
die spätere Einrichtung vor. Die generischen Downloads enthalten keinen Plan.

In SimpleOffice lässt sich die Datei unter **Bücher und Gegenstände erfassen →
Mini-Station vorbereiten** herunterladen. Das Formular verwendet die bestehende
Anmeldung und den normalen CSRF-Schutz. Der Download verändert weder den
Inventarbestand noch Datenträger. Kopplung und Einspielen des Plans auf die
Station sind noch nicht Teil des Webschritts.

### Ein lokales Abbild mit Einrichtungsplan bauen

Auf dem vorbereiteten Linux-Buildrechner kann die heruntergeladene Datei
vor dem SD-Schreibschritt in ein neues, getrenntes Abbild übernommen werden:

```bash
bash hardware/mini-station/build_image.sh trixie-arm64 /tmp/mini-lager-1 --plan ./plan.json
```

Dabei entstehen `simpleoffice-ministation-trixie-arm64-configured.img.xz` und
`SHA256SUMS`. Der Plan enthält keine WLAN-Zugangsdaten, Kopplungscodes oder
Nutzerdaten außer der von dir gewählten Stationsbezeichnung. Das allgemeine
CI-Abbild bleibt ohne Plan. Das Skript beschreibt keine SD-Karte; es montiert
nur eine selbst angelegte temporäre Image-Datei. WLAN und Kopplung folgen
separat.

### USB-Leser vor dem Flashen prüfen

Unter **Mini-Station vorbereiten** den vorhandenen USB-Leser an einem bereits
laufenden Rechner im Tastaturmodus prüfen. Zuerst EAN-13, anschließend QR
mit `BOX-YZ-07`. Bei 1D-Lesern denselben Code-128-Test wählen. Prüfe Y/Z,
Bindestriche und das ausgegebene Abschlusszeichen. Das Feld speichert oder
sendet nichts. Es prüft keine tatsächliche QR-Fähigkeit ohne Scan und macht
keine Aussage über Treiber oder Verbindung am konkreten Pi.

### Startbericht im Browser lesen

Wenn der Mini-Station-Startbericht bereits als Datei vorliegt, wähle unter
**Mini-Station vorbereiten → Startbericht der Station prüfen** die
`state.json` aus. Die Seite zeigt das gemeldete Board, das Image-Profil
und ob die Einrichtungsdatei angenommen wurde. Ein nicht zum Image passendes Board wird entsprechend gekennzeichnet. Die Datei bleibt
im Browser. Das ist keine Live-Verbindung, kein Beleg eines physischen
Starts und keine Freigabe für eine Kopplung.

Die Vorschau übernimmt keine Datei von der Station. Der lokale
Bereitschaftsdienst legt den Bericht unter
`/run/simpleoffice-scanstation/state.json` ab. Dort kann ihn ein
lokaler Administrator zu Diagnosezwecken lesen. In diesem Feld keine
Netzwerkberichte, Zugangsdaten oder `plan.json` auswählen.

## WLAN und Ethernet beim ersten Start prüfen

Die normale Bereitschaftsprüfung bleibt netzwerkisoliert und verbindet die
Station nicht automatisch. Ein separater Einmal-Timer erstellt etwa 70 Sekunden
nach dem Start einen privaten Schnappschuss unter
`/run/simpleoffice-scanstation-network/network.json`. Er wartet nicht auf
`network-online.target`. Die Datei liegt nur im laufenden System und kann
durch einen lokalen Administrator kopiert oder mit
`sudo systemctl restart simpleoffice-scanstation-network.service`
nach einer Änderung erneut erzeugt werden. Der Dienst liest nur Kernelstatus,
hat keine Netzwerk-Administrationsrechte und kann keine IP-Verbindung öffnen.
Ein späterer Adresswechsel erscheint nicht automatisch im alten Bericht.

Für die Abnahme kann der lokale Host auch außerhalb der beiden Dienste
folgende Statusausgabe erzeugen:

```bash
python3 -I /usr/lib/simpleoffice-scanstation/station_health.py --network-status > network.json
```

Erzeuge nach einer Änderung von Kabel, Stick oder Router einen neuen Bericht.
Neuere Berichte unterscheiden IPv4 und IPv6; ein IPv6-only-Link wird nicht
als vorhandene IPv4-Adresse ausgegeben. Der Bericht bestätigt weder die
Vergabe per DHCP noch die Erreichbarkeit einer anderen Station.

Die Datei lässt sich in **Mini-Station vorbereiten → WLAN- und Ethernet-Status prüfen**
lokal im Browser anzeigen. Es findet kein Upload, Verbindungsversuch oder
Anmeldetest statt. Der Zeitpunkt und die Zuordnung dieses Schnappschusses
zur tatsächlichen Station sind durch die Anzeige nicht bestätigt.

Der Befehl liest lokal den Kernelzustand über `ip` (Paket `iproute2`).
Er ändert keine Einstellungen, kontaktiert keinen Server und gibt weder
Adressen, Schnittstellennamen noch Zugangsdaten aus. WLAN und Ethernet
werden getrennt ausgewiesen. `waiting` oder `down` benennt keinen Fehlergrund;
der Status kann ein falsches Kennwort nicht von fehlender Funkabdeckung
unterscheiden. `ip: present` belegt eine Adresse, nicht die Erreichbarkeit
von SimpleOffice. `pairing: not_implemented` bedeutet, dass es in diesem
Image noch keine Kopplung gibt. Fehlt `ip` oder wird kein verwertbarer
Snapshot gelesen, meldet der Befehl `network_probe: unavailable`.

Hardware-Abnahme getrennt je Modellrevision und Image-Prüfsumme protokollieren:

1. Ein Pi mit Ethernet kann den ersten Start ohne WLAN als eigene Prüfung
   zeigen. Dann Link- und IP-Stufe getrennt notieren.
2. Auf einem tatsächlich vorhandenen WLAN-Modell eine isolierte
   2,4-GHz-Testumgebung verwenden, ohne Desktop-Sitzung. Nach Kaltstart mit
   funktionierenden lokalen Zugangsdaten getrennt prüfen: Link, Adresse,
   anschließend Kopplung (sobald implementiert).
3. Fehlende und falsche Testdaten sowie die Korrektur testen. Keine
   Zugangsdaten, IP-Adressen oder SSIDs in CI-Artefakte übernehmen.

Die lokalen Tests prüfen modellierte Kernelantworten und Fehler des
Diagnosebefehls. Kein Nachweis für WLAN-Anmeldung, DHCP oder Pi-Kaltstart.

### Debian-Dateispeicher für ein ausstehendes Geräteereignis

Der gemeinsame Geräte-Puffer hat einen separat getesteten Adapter für
Debian mit CPython. Ein späterer Stationsclient muss ein eigenes Verzeichnis
pro bestätigter Kopplung mit Modus 0700 anlegen und die Zugriffe auf denselben
Puffer seriell ausführen. Die Datei enthält ausschließlich den kurzen
Eingangsframe oder den nächsten Zähler, keine Zugangsdaten. Sie wird mit
Modus 0600 geschrieben, vor dem atomaren Austausch synchronisiert und erst
nach erfolgreicher Synchronisierung des Verzeichnisses freigegeben.
Eine fehlende oder beschädigte Datei startet keine neue Kopplung. Bei einem
Abbruch während der erstmaligen Einrichtung kann eine erneute ausdrückliche
Einrichtung nötig sein; niemals still eine bereits verwendete Kennung
zurücksetzen.

```bash
cd hardware/mini-station
python3 -m unittest -v test_debian_event_storage
```

Der Test nutzt das lokale Dateisystem und getrennte Prozesse. Die
Fehler beim Synchronisieren werden gezielt simuliert. Zwei weitere Fälle
beenden den schreibenden Prozess tatsächlich per SIGKILL vor beziehungsweise
nach dem atomaren Austausch. Wiederholte Abbrüche lassen nicht mehr als
eine temporäre Datei zurück. Der Linux-Kernel wird dabei nicht neu gestartet.
Der Adapter ist noch
nicht an den Debian-Bootdienst, einen Netzwerktransport oder eine
Microcontroller-Firmware angeschlossen. Der Test ersetzt keine
Stromausfallprüfung auf einer SD-Karte.

Der Image-Build führt drei getrennte ARM64-Python-Prozesse auf der
eingehängten ext4-Partition des temporären Abbilds aus: Schreiben,
erneut lesen und quittieren, mit der nächsten Nummer fortfahren. Der
Test läuft ohne Root im Prozess und ohne Netzwerk. Das Build-Skript
entfernt die Testdateien vor dem Packen; der Adapter startet dadurch
noch nicht als Stationsdienst. Das ist ARM64-Userland auf dem Kernel
des Build-Rechners, kein Debian-Kernelstart oder Neustart.

### WLAN-Funktionen des konkreten Geräts prüfen

Auf dem gestarteten Debian-Gerät, wenn das Debian-Paket `iw` vorhanden ist:

```bash
python3 -I /usr/lib/simpleoffice-scanstation/wifi_capabilities.py > wifi-capabilities.json
```

Öffne in der Mini-Station-Einrichtung „USB-WLAN-Stick und eingebauten Funk
prüfen“ und wähle die Datei. Sie wird nur im Browser gelesen, nicht
hochgeladen. Der Befehl liest nur die Fähigkeiten des WLAN-Treibers. Er verbindet kein
Netz und gibt keine SSIDs, Adressen oder Funkgerätenamen aus. Pro Funkgerät
meldet `ap_client_channels: 1`, dass der Treiber WLAN-Client und Hotspot
gleichzeitig auf einem Kanal erlaubt. `null` bedeutet, dass diese Kombination
nicht nachgewiesen ist, selbst wenn beide Modi einzeln auftauchen.
`mesh_point_declared` ist die separate Treiberangabe zu 802.11s.
Bei `unavailable` hilft das Feld `reason` beim Eingrenzen: `iw_missing`
heißt, dass zuerst das Debian-Paket `iw` aus den konfigurierten Debian-Quellen
benötigt wird. `no_radio_reported` bedeutet, dass `iw list` erfolgreich lief,
aber kein Funkgerät meldete. `probe_failed` und `probe_timeout` sind
Treiber-/Aufruffehler bzw. ein überschrittenes Zeitlimit, kein fehlendes
Funkgerät. `output_too_large` kennzeichnet verworfene übergroße Ausgabe.
Eine angezeigte Fähigkeit ersetzt keinen Test
von Kaskade, Kopplung, Wiederverbindung oder Videoübertragung.

Die Build-Downloads führen zusätzlich `wifi-packages.json` mit. Dort stehen
die installierten Versionen von `iw`, `firmware-brcm80211`,
`raspi-firmware`, `network-manager`, `wpasupplicant`, `iwd` und `hostapd`
im Debian-Abbild (`null` für nicht installiert). So lässt sich schon vor
dem Flashen unterscheiden, welche Client- und Hotspot-Komponenten
enthalten sind. Vorherige Berichte enthielten nur Werkzeug und Firmware.
`sha256sum --check --strict SHA256SUMS` prüft auch diese Datei.
Der Bericht liest nur Paketmetadaten, installiert nichts und weist
keinen aktiven Dienst nach. Für einen WPA2/WPA3-Test am Pi weiter das
Board, den gestarteten Kernel und die tatsächlich geladene Funkfirmware
getrennt erfassen.


### Getrennter ARM64-Test der WLAN-Client-Pakete

Der GitHub-Job `Verify Debian WLAN client packages on ARM64` installiert
`iw` und `wpasupplicant` ausschließlich in einer wegwerfbaren, auf Debian
13 basierenden Testumgebung. Die Installation nutzt signierte Debian-
Paketlisten und startet keine Dienste. Der anschließende Lauf prüft
beide Programme und ihre Versionen unprivilegiert ohne externes Netz
oder Funkgerät. Das prüft nur das Paketangebot und die Ausführbarkeit
auf ARM64. Die beiden Standard-SD-Abbilder bleiben unverändert.

Der optionale Trixie-Build integriert dieselben Client-Pakete in eine
separate SD-Datei. Er lädt die Pakete über Debians signierte APT-Quellen
und installiert sie anschließend im frisch gemounteten Image ohne
Netzwerk. Die Installation startet keine Dienste; der WLAN-Dienst
bleibt für den ersten Start maskiert. Es werden keine SSID oder
Zugangsdaten eingebaut. Die Build-Abnahme prüft die tatsächlichen
Programmdateien und das Paket-Inventar, nicht die Verbindung.

```sh
bash hardware/mini-station/build_image.sh trixie-arm64 /pfad/zu/neuem-verzeichnis --wifi-client
```

Dieser Modus benötigt einen nativen ARM64-Buildrechner und schreibt
`simpleoffice-ministation-trixie-arm64-wifi-client.img.xz`. Im separaten
GitHub-Job liegt es nach bestandenem Lauf als
`trixie-ministation-wifi-client-test`. WLAN-Freigabe, Mesh und Klingelprofil
auf dem Pi sind damit noch nicht eingerichtet.

Das optionale Image enthält außerdem einen lokalen Assistenten für
ein einzelnes WPA2-Personal-Profil. Der Assistent fragt die Passphrase
versteckt ab und speichert nur den abgeleiteten Schlüssel. Auch diese
Datei ist ein Zugangsschlüssel und bleibt lokal; nicht teilen, nicht in
Git einchecken. Er überschreibt keine bestehende Datei.

```sh
python3 -I /usr/lib/simpleoffice-scanstation/prepare_wifi_client.py "$HOME/wlan-test.conf"
```

Der Befehl erzeugt nur die Datei. Er aktiviert keinen Dienst, ändert
keine Netzkonfiguration und verbindet den Pi nicht. WPA3-only und
eine automatische Einrichtung über das Web sind noch nicht angebunden.

Für einen isolierten Test-AP kann derselbe Assistent separat eine
systemd-networkd-Datei für genau eine WLAN-Schnittstelle erzeugen:

```sh
python3 -I /usr/lib/simpleoffice-scanstation/prepare_wifi_client.py "$HOME/wlan-test.network" --dhcp-interface wlan0
```

Die Datei fordert nur eine IPv4-Adresse an. Über DHCP gelieferte
Standardroute, statische Routen, DNS und NTP werden nicht übernommen.
Auch sie wird nur vorbereitet, nicht aktiviert. Auf einer separaten
Teststation muss der Administrator das passende WLAN-Interface prüfen
und beide Dateien ausdrücklich installieren bzw. aktivieren. Vor
Aktivierung vorhandene Netzwerkprofile beachten; die Standard-Images
und andere Schnittstellen werden nicht geändert.

### Optionales Forky-Startbild

Die Pi-Abbilder liefern unter
`/usr/share/plymouth/themes/simpleoffice-forky/` ein eigenes Plymouth-Theme:
eine fotorealistische rot verchromte Gabel mit eingearbeiteter Debian-Spirale
auf dunklem Stein. Das Einzelbild hat 800 × 600 Pixel ohne Text oder Reste
einer Collage. Bei einem anderen Bildformat bleiben die Proportionen erhalten.
Das ist ein statisches Motiv; Rotation und Tellerübergang sind nicht Teil
dieser Fassung.

Das Theme wird **nur mitgeliefert**, nicht als Standard aktiviert. Der
Image-Build verändert dafür keine Kernelparameter, kein Initramfs, keinen
Bootloader und keine Login-Einstellung. Auf einem Testgerät mit installiertem
Plymouth und dessen Skripttreiber kann der Betreiber die aktuelle Auswahl
mit `plymouth-set-default-theme` notieren und das Theme mit
`sudo plymouth-set-default-theme -R simpleoffice-forky` ausdrücklich wählen.
Der Startpfad muss dort bereits Plymouth-Splash unterstützen. Zur Rückkehr
wieder das zuvor notierte Theme wählen; die Textkonsole bleibt der
Diagnosepfad. Vor produktivem Einsatz Rendern, Bildschirmwechsel und etwaige
Startabfragen am konkreten Gerät testen. Kein offizielles Debian-Theme.

Siehe [Debians Dokumentation zur Theme-Auswahl und zum Initramfs](https://manpages.debian.org/trixie/plymouth/plymouth-set-default-theme.1.en.html).

### CSI-Vorschau für die Klingelstation (Debian 13 ARM64)

`bash build_image.sh trixie-arm64 ./csi-test --csi-camera` baut ein separates
Testabbild für den Pi Zero 2 W auf der bisherigen Debian-13-ARM64-Basis. Es
enthält WLAN-Client-Werkzeuge, native libcamera-/GStreamer-Pakete und Cockpit
mit weiterhin deaktiviertem Webzugang. Weder ein WLAN noch ein Kameradienst wird
beim Bauen oder durch diese Option automatisch eingerichtet. Die übrigen
Images (auch x64 und Forky) ändern ihren Paketumfang nicht. Das optionale
`camera-packages.json` nennt die eingebauten Paketversionen und wird mit dem
Abbild prüfsummengeprüft. Ein synthetischer JPEG-Test läuft im Dateisystem
dieses Abbilds ohne Netzwerk und ohne angeschlossene Kamera.

Vor Ort zuerst `cam -l` unter dem Stationskonto prüfen. Für den eigentlichen
privaten Bildversand ist der gesonderte Klingel-Stand aus PR #1409 nötig;
das Image installiert nicht automatisch SimpleOffice4Me, die Kopplung oder
einen Kameraempfänger. Bootdateien und Gerätebaum bleiben unverändert. Ein
originaler Zero/Zero W ohne „2“ ist kein ARM64-Ziel dieser Variante. Kamera,
Kabel, Kernel und Bildanzeige auf echter Hardware separat prüfen.

### Originaler Zero / Zero W / WH: ARMv6 statt ARM64

Diese Geräte nutzen eine gemeinsame Debian-13-`armel`-Basis. Das
ARM64-Abbild für den Zero 2 W (auch das CSI-Testimage) ist für sie
nicht geeignet. Die Paket- und QEMU-Prüfungen unterscheiden den Kernel,
die USB-WLAN-Software und die Kamera-Software von echter Geräteabnahme.

- **Zero bis Revision 1.2:** Kein CSI-Anschluss. Als Bildquelle kommt eine
  UVC-USB-Kamera infrage. Originale Zero ohne „W“ brauchen fürs Funknetz
  einen unterstützten USB-WLAN-Adapter.
- **Zero Revision 1.3, Zero W und WH:** CSI vorhanden; Zero W/WH haben
  zusätzlich eingebautes WLAN. USB-WLAN bleibt möglich, sofern Linux den
  jeweiligen USB-Chipsatz unterstützt.
- **Zero 2 W, mit oder ohne bestückte Leiste:** Eigenes ARM64-Testimage.

WLAN-Stick und USB-Kamera benötigen zusammen einen USB-OTG-Hub, bei Bedarf
mit eigener Stromversorgung. Ein Funkstick ist keine automatische
Mesh-Freigabe. Die Erkennung und WLAN-Anmeldung des konkreten Geräts sowie
die Aufnahme mit echter Kamera bleiben gesonderte Hardwaretests. QEMU
prüft hier keine USB- oder Funkhardware. Das ARMv6-Testfixture ist noch
kein flashbares SD-Abbild.

Die getrennte Layout-Prüfung baut aus zwei regulären Dateien eine
partitionierte SD-Testdatei (FAT32 für Firmware, ext4 für Debian). Sie
liest die Partitionstabelle mit `sfdisk` zurück, prüft beide Volumes und
vergleicht ihre Inhalte. Die Assemblierung lehnt vorhandene Ausgabepfade,
Symlink-Eingaben und unpassende Volumes ab. Es werden keine Blockgeräte
geöffnet und nichts gemountet. Dieser Test prüft noch keinen Start eines
vollständigen Debian-Systems von SD.

Der native Debian-13-Kandidat für Zero/Zero W/WH nutzt den gepinnten
Debian-Root und signierte Debian-Pakete. Der Debian-Firmware-Hook erstellt
Startdateien und Gerätebäume; die Root- und Boot-Partition werden per
PARTUUID referenziert. Das Abbild enthält USB-WLAN-Firmware, Kamera- und
Audio-Werkzeuge und Cockpit. WLAN ist nicht vorkonfiguriert, SSH und
Cockpit sind bis zur bewussten Einrichtung gesperrt. Es werden weder
Kontodaten noch persönliche Schlüssel mitgeliefert. Der Workflow verpackt den Kandidaten nur nach bestandenem Systemstart.
Ein separater Lauf lädt das Abbild herunter und verifiziert beide SHA-256-
Prüfsummen und die Partitionstabelle.

Die zusätzliche QEMU-Abnahme liest Kernel, Initramfs und Gerätebaum
direkt aus der FAT-Partition des Kandidaten und startet Debian von seiner
ext4-SD-Partition. Sie verlangt eine eingehängte Firmware-Partition,
einen erfolgreichen Stationsdienst und das Mehrbenutzer-Ziel. Ein
temporärer emulator-spezifischer Gerätebaum umgeht eine Abweichung im
QEMU-Power-Controller. Für den Test nutzt QEMU dieselbe serielle Konsole
wie die RAM-Prüfung. Bei einem Startabbruch protokolliert der Test
zusätzlich die Position des emulierten Prozessors. Gerätebaum und
Startargumente auf SD bleiben unverändert.
GPU-Startfirmware, echtes USB/WLAN und Kamera werden dadurch nicht geprüft.

### Optionaler schlüsselbasierter Testzugang für den ursprünglichen Zero

Der lokale Helfer erzeugt ein NoCloud-Seed mit **genau einem öffentlichen
Ed25519-Schlüssel**. Er verändert die SD-Datei nicht und verbindet nichts.
Nur wenn du diesen Administrationszugang bewusst möchtest:

```bash
python3 hardware/mini-station/prepare_zero_seed.py ./zero-seed \
  --user so4me-test --public-key "$HOME/.ssh/id_ed25519.pub" --enable-ssh
```

Der frische Ordner enthält `user-data` und `meta-data` für ein separat
bereitgestelltes NoCloud-Volume namens `CIDATA`. Dies erlaubt einen
Administrations-Login ohne Passwort; SSH-Tunnel und Weiterleitungen werden
nicht erlaubt. Verwende den Test nur in einem abgegrenzten lokalen Netz,
ohne Router-Portweiterleitung. Der private SSH-Schlüssel bleibt am PC.
Das Seed speichert kein WLAN-Passwort, aktiviert Cockpit nicht und ersetzt
keine Netzwerkeinrichtung. Den Seed-Zugang auf dem echten Zero mit USB und
Netzwerk noch prüfen.

Die neuere, erweiterte Form von `network.json` enthält eine
UTC-Beobachtungszeit und bis zu acht einzelne WLAN-Schnittstellen. Auf
Stationen mit eingebautem und USB-WLAN verdeckt eine Adresse der einen
Schnittstelle nicht mehr den fehlenden Verbindungsaufbau der anderen.
Die Nummer gilt nur innerhalb der Momentaufnahme. Schnittstellennamen,
SSID, MAC- und IP-Adressen und DHCP-Optionen werden nicht exportiert.
Die Busart ist eine Sysfs-Beobachtung, keine Geräte-Identität.

Manueller Bericht nach einem erneuten Verbindungsversuch:
`python3 -I /usr/lib/simpleoffice-scanstation/station_health.py --network-details --network-status > network.json`.
Die Station fragt ausschließlich lokal und lesend Kernelzustand und, wenn
verfügbar, NetworkManager über D-Bus ab. Eine beobachtete DHCPv4-Konfiguration
ist zusätzlich ausgewiesen. Eine statische IPv4-Adresse, IPv6 ohne IPv4
oder fehlende D-Bus-Daten werden nicht als DHCP-Fehler gewertet. Der Bericht
prüft keine Erreichbarkeit und startet weder WLAN noch Kopplung.
Alte Berichte und der bisherige CLI-Aufruf ohne `--network-details`
bleiben lesbar. Die Browseransicht lehnt ungültige UTC-Kalenderdaten ab,
statt sie durch JavaScript stillschweigend in einen anderen Tag umzuwandeln.
Die Abfrage verwendet das Debian-Werkzeug `gdbus` aus `libglib2.0-bin`.
Fehlt NetworkManager oder der Zugriff auf den lokalen Systembus, bleiben
nur die Kernelbeobachtungen sichtbar; es wird kein Netzwerkdienst gestartet.

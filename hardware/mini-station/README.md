# SimpleOffice Mini-Station auf nativem Debian

Der Entwurf setzt auf Debian Cloud Images für Raspberry Pi, nicht Raspberry Pi
OS. Die vorhandene Bootpartition und Firmware werden nicht ersetzt. Nur ein
kleiner, unprivilegierter SimpleOffice-Bereitschaftsdienst wird im Debian-
Dateisystem installiert. Der generische Build enthält weder WLAN-Zugangsdaten
noch Anmeldedaten, Kopplungscodes oder kundenspezifische Stationseinstellungen.

| Ziel | Basis-Kandidat | Noch nicht belegt |
| --- | --- | --- |
| Zero 2 W, Pi 3 | Debian 13 (Trixie), ARM64, Raspberry-Pi-Cloud-Image | Board-Boot, WLAN, Kamera/USB, Ausstattung je Revision |
| Pi 5 | Debian 14 (Forky), ARM64, ausdrückliche Test-Vorschau | Board-Boot, EEPROM, Hardware und Produktionseignung |
| Pi 1 B, originaler Zero/Zero W | eigener Debian-armel-Legacy-Pfad, nicht in diesem Build | bootfähige Basis, Paketversorgung, Performance und reale Geräte |
| Displays und USB-Hubs | optionale Hardwareprofile | spezifische SPI-/HDMI-/USB-Treiber und analoge Konverter; S-Video nicht mit Composite gleichsetzen |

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

Auf einem eigenen, isolierten Linux-Buildrechner mit Loop-Geräten,
QEMU ARM64 Linux-user, curl und xz:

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

## Offene Produktintegration

Im aktuellen Prototyp startet nur der lokale Bereitschaftsschritt, der
„unpaired“ ohne WLAN-Verbindung schreibt. Scanner-Agent, Web-Assistent,
SD-Schreiber, WLAN-Übertragung, Einmal-Kopplung, Reset und echte Lagerbuchungen
sind nicht in diesem Stand enthalten. Die endgültige Einrichtung soll ohne
SSH auskommen. Beschrieben wird später nur der ausdrücklich ausgewählte
Datenträger; es gibt hier keine automatische SD-Beschreibung. Keine
physische Boot-, Scanner-, Kamera- oder Displayprüfung erfolgt.

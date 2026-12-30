# SimpleOffice4Me als Debian-Systempaket

Die Paketierung trennt Client- und Lizenz-Master-Builds bewusst. `packaging/build-fpm.sh` ist nur das interne Backend und soll nicht direkt gestartet werden.

## Build-Abhaengigkeiten

```bash
./build-dep.sh
```

`build-dep.sh` installiert Python, pip/venv, Ruby, fpm, Compiler, Debian-Paketwerkzeuge sowie Header und Rust/Cargo-Fallbacks fuer native Python-Pakete.

## Client bauen

Einmalig die lokale Vorlage kopieren:

```bash
cp packaging/build-client.local.sh.example packaging/build-client.local.sh
```

Danach in `packaging/build-client.local.sh` die nicht geheime Master-Identitaet eintragen, insbesondere die feste Master-URL. Die Datei ist durch `.gitignore` ausgeschlossen und wird auch explizit nicht in das Paket kopiert.

Build:

```bash
bash packaging/build-client.sh
```

Das erzeugte Paket ist standardmaessig `simpleoffice4me-client`.

## Lizenz-Master / Server bauen

Einmalig:

```bash
cp packaging/build-server.local.sh.example packaging/build-server.local.sh
```

Dort die oeffentliche Server-URL und Peer-ID eintragen. Alternativ koennen automatisierte Builds die nicht geheimen Werte direkt als Umgebungsvariablen setzen:

```bash
export SIMPLEOFFICE_SERVER_PUBLIC_URL=https://office.example.invalid
export SIMPLEOFFICE_SERVER_PEER_ID=license-master
bash packaging/build-server.sh
```

Beim lokalen Build mit Konfigurationsdatei genuegt weiterhin:

```bash
bash packaging/build-server.sh
```

Das erzeugte Paket ist standardmaessig `simpleoffice4me-server` und wird fest im Lizenz-Master-Modus gebaut.

## Geheimnisse

Tokens, Passwoerter und private Schluessel gehoeren **nicht** in:

- `build-client.local.sh`
- `build-server.local.sh`
- Git-Commits
- Build-Parameter
- `app/build_master.py`

Der Lizenz-Master/Federation-Token wird erst auf dem installierten Rechner lokal gesetzt:

```bash
sudo bash /opt/simpleoffice4me/packaging/configure-license-secret.sh
```

Das Skript fragt den Token verdeckt ueber stdin ab und schreibt ihn mit restriktiven Dateirechten nach `/etc/simpleoffice4me/simpleoffice.env`. Dadurch erscheint der Token nicht als Kommandozeilenargument.

## Unveraenderlicher Master im Client

Beim Client-Build werden nur diese nicht geheimen Angaben in `app/build_master.py` des Pakets geschrieben:

- Master-Basis-URL
- Master-Peer-ID
- Rolle Client/Server

Es gibt absichtlich keine Laufzeit-Einstellung fuer die Master-URL. Ein installierter Client kann daher nicht auf einen anderen Abrechnungs-Master umgestellt werden; dafuer ist ein neuer Client-Build erforderlich. Wer den Source Code selbst auscheckt, kann mit seinem eigenen lokalen Build-Skript einen eigenen Master definieren.

## Was im Paket enthalten ist

- Anwendung unter `/opt/simpleoffice4me`
- eigenes Python-Venv unter `/opt/simpleoffice4me/.venv`
- beim Build erzeugtes Wheelhouse fuer Offline-Installation
- Kommando `/usr/bin/simpleoffice4me`
- systemd-Unit `simpleoffice4me.service`
- systemd-Unit `simpleoffice-mini-services.service`
- socket-aktivierter Firewall-Agent `simpleoffice-firewall-agent.socket` / `.service`
- Laufzeitkonfiguration `/etc/simpleoffice4me/simpleoffice.env`
- persistente Instanzdaten unter `/var/lib/simpleoffice4me`

Lokale Buildkonfigurationen, `*.secret.sh`, `packaging/private/`, Runtime-Datenbanken und VCS-Metadaten werden nicht in das Paket aufgenommen.

## Installation

```bash
sudo apt install ./dist/packages/simpleoffice4me-client_3.0.0-1_amd64.deb
sudo systemctl start simpleoffice4me
systemctl status simpleoffice4me
```

Beim Server entsprechend das `simpleoffice4me-server`-Paket installieren.

Direkt nach der Installation zeigt `postinst` die im Paket festgeschriebene Master-Identitaet an: gesetzt/nicht gesetzt, Rolle, Ziel-URL und Peer-ID. Dieselbe Information wird bei jedem Start ins Terminal bzw. systemd-Journal geschrieben und kann jederzeit ohne Neustart abgefragt werden:

```bash
simpleoffice4me master-status
```

Die Ausgabe nennt auch die Herkunft der Werte. URL und Peer-ID liegen als nicht geheime Build-Identitaet in `app/build_master.py` des installierten Pakets. Sie werden absichtlich **nicht** aus `/etc/simpleoffice4me/simpleoffice.env` oder anderen Laufzeitvariablen ueberschrieben. Eine Aenderung erfolgt kontrolliert durch einen neuen Paket-Build mit neuer URL/Peer-ID und anschliessende Installation dieses Pakets.

Standardmaessig lauscht SimpleOffice4Me nur auf `127.0.0.1:8080`. Fuer Reverse Proxy oder anderen Port `/etc/simpleoffice4me/simpleoffice.env` aendern und anschliessend:

```bash
sudo systemctl restart simpleoffice4me
```

## Abhaengigkeiten und Daten

Als Basisabhaengigkeiten werden CPython 3.11–3.14 (3.10 ausschließlich Canonical-Systempaket auf Ubuntu 22.04 bis 31.05.2027 gemäß [Runtime-Policy](../docs/PYTHON_RUNTIME_SUPPORT.md)), `python3-venv`, `git` und `ca-certificates` eingetragen. Beim **Server-Paket** werden zusaetzlich Poppler, Tesseract OCR (Deutsch/Englisch), ImageMagick, Ghostscript, Java, FFmpeg, Coturn, ClamAV samt Daemon, LibreOffice, CUPS-Client, rsync/OpenSSH-Client, iproute2 und nftables als echte `Depends` eingetragen. Damit installiert `apt` den vollstaendigen Server-Funktionssatz automatisch. Beim Client bleiben diese Werkzeuge `Recommends`.

Das Server-Paket baut außerdem die Python-Extras `ocr`, `sftp`, `banking` und `erasure` samt Abhaengigkeiten in das Offline-Wheelhouse ein. `postinst.sh` installiert diese Extras ohne Internetzugriff aus dem Paket. Das PyFinTS-Wheel wird gegen die fest hinterlegte Prüfsumme geprüft; die zugehörigen LGPL-Quellen, Lizenz, Patch und Austauschanleitung befinden sich in `/opt/simpleoffice4me/libs/python-fints/`.

Programmdateien liegen unter `/opt`, Benutzerdaten und Instanzkonfiguration unter `/var/lib/simpleoffice4me`. Paketupdates ueberschreiben keine Dokumente oder Instanzdaten. Auch `apt purge` loescht `/var/lib/simpleoffice4me` absichtlich nicht automatisch.


## Reproduzierbares Server-Artefakt

Der GitHub-Workflow `Server DEB build` baut das Serverpaket gezielt in Debian 12. Dadurch werden native Offline-Wheels gegen die Python-/glibc-Basis des Zielsystems gebaut. Das Paket bindet die Python-Minor-Serie an die beim Build verwendete Version, damit ein Offline-Wheelhouse nicht versehentlich mit einer inkompatiblen Python-ABI installiert wird. Der Workflow prueft danach die Debian-Abhaengigkeitsaufloesung und installiert die Python-Extras testweise komplett offline aus dem erzeugten Paket.

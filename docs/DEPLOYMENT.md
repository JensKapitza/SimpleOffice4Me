# SimpleOffice4Me bereitstellen

SimpleOffice4Me kann nativ, in einer Linux-VM oder per Docker betrieben werden. Entscheidend ist, ob nur Web/Federation oder auch DHCP, DNS, TFTP/PXE und Routing/NAT genutzt werden sollen.

## Entscheidungshilfe

| Variante | Web/Federation | Druck | DHCP/DNS/TFTP | Routing/NAT | Empfehlung |
| --- | --- | --- | --- | --- | --- |
| Docker Standard | ja | Linux-CUPS optional | nein | nein | Web/Federation |
| Docker LAN | ja | Linux-CUPS optional | ja, Linux + Host-Netz | ja, mit Host-Vorbereitung | kompakter Linux-Server |
| Linux-VM | ja | Netzwerkdruck/CUPS | ja | ja | beste Isolation für alle Funktionen |
| Debian/Ubuntu nativ | ja | ja | ja | ja | kleinster Overhead |

Federation läuft über HTTP(S) und benötigt keine privilegierten Netzwerkrechte. Privilegien sind nur für den getrennten Mini-Services-Worker nötig.

## Vor dem öffentlichen Betrieb

Die Waitress-Anwendung sollte nicht direkt aus dem Internet auf Port 8080 erreichbar sein. Empfohlen ist ein Reverse Proxy wie Caddy, nginx oder Traefik mit TLS. SimpleOffice bleibt intern auf `127.0.0.1:8080`; hinter genau einem vertrauenswürdigen Proxy wird `SIMPLEOFFICE_TRUSTED_PROXY_HOPS=1` gesetzt.

Jede Federation-Instanz benötigt einen langen zufälligen `SIMPLEOFFICE_FEDERATION_TOKEN` und eine stabile `SIMPLEOFFICE_FEDERATION_PEER_ID`. Geheimnisse gehören weder in Images noch in Git.

DHCP, DNS und TFTP niemals ungefiltert ins Internet freigeben. Diese Dienste gehören auf die LAN-Schnittstelle. Vor Aktivierung prüfen, ob dort bereits DHCP/DNS/TFTP läuft.

## 1. Docker Standard: Web und Federation

Voraussetzungen: Docker Engine und Docker Compose Plugin auf Linux.

```bash
cp deploy/docker/.env.example deploy/docker/.env
# .env bearbeiten; Federation-Token und Peer-ID setzen

docker compose --env-file deploy/docker/.env \
  -f deploy/docker/compose.yaml up -d --build

docker compose -f deploy/docker/compose.yaml ps
```

Standardmäßig wird nur `127.0.0.1:8080` veröffentlicht. Der interne Container-Port bleibt fest 8080; der Host-Port kann mit `SIMPLEOFFICE_HTTP_PORT` geändert werden. Für einen LAN-Test kann `SIMPLEOFFICE_BIND_ADDRESS=0.0.0.0` gesetzt werden. Für einen öffentlichen Server sollte der Reverse Proxy dagegen auf den lokalen Port weiterleiten.

Für einen direkten LAN-Zugriff über HTTPS kann der optionale Proxy gestartet
werden, ohne den Web-Backend-Port auf dem Host freizugeben. Anleitung und
Einstellungen: [HTTPS-LAN-Proxy](DESKTOP_LAN_PROXY_SCREEN_VIEWER.md#docker-konfiguration).
Der Overlay-Port wird nur an `SIMPLEOFFICE_LAN_PROXY_PUBLISH_ADDRESS`
gebunden; eine einzelne LAN-IP statt `0.0.0.0` erlaubt eine gezielte
Host-Firewallregel.

Daten liegen persistent im Volume `simpleoffice-data`. Ein Image- oder Container-Update löscht dieses Volume nicht.

### Rechte des Webcontainers

Der Container startet nur zur Initialisierung eines neuen Volumes als root. Dafür bleiben nach `cap_drop: ALL` lediglich `CHOWN`, `SETUID` und `SETGID`. Anschließend wird Waitress mit `gosu` als Benutzer `simpleoffice` (UID/GID 10001) gestartet. Der Webprozess besitzt keine DHCP-/Routing-Capabilities.

### Host-Drucker aus Docker

Unter Linux kann SimpleOffice den CUPS-Spooler des Hosts verwenden. Der Zugriff
bleibt opt-in und wird über einen Compose-Override nur für den Webcontainer
freigegeben. Ermittle die Gruppen-ID des Host-Sockets:

```bash
stat -c '%g' /run/cups/cups.sock
```

Starte SimpleOffice anschließend mit dieser Gruppen-ID und dem optionalen
Socket-Pfad:

```bash
CUPS_SOCKET_GID="$(stat -c '%g' /run/cups/cups.sock)" \
  docker compose --env-file deploy/docker/.env \
  -f deploy/docker/compose.yaml \
  -f deploy/docker/compose.cups.yaml up -d --build
```

Der Override bindet nur `/run/cups/cups.sock` ein. Der Prozess bleibt unter UID
10001; der Einstiegspunkt erhält für diesen Start ausschließlich die
konfigurierte numerische Socket-Gruppe und verwirft andere Zusatzgruppen. Der
Socket muss für diese Gruppe les- und schreibbar sein. Passe bei abweichendem
Host-Pfad `CUPS_SOCKET_PATH` an. Prüfe danach `/admin/settings/printers`; dort
werden auch in CUPS deaktivierte Warteschlangen sichtbar markiert. Aufträge an
deaktivierte Warteschlangen werden von CUPS möglicherweise zurückgehalten, bis
die Warteschlange auf dem Host wieder aktiviert wird.

Für einen entfernten oder per IP erreichbaren CUPS-Server kann stattdessen
`CUPS_SERVER=host.docker.internal:631` in `deploy/docker/.env` gesetzt werden.
Der Server muss Netzwerkzugriffe aus dem Container erlauben. Druckaufträge
werden über genau den konfigurierten CUPS-Server eingereicht. Ein Linux-Container
kann den Windows-Host-Spooler nicht wie eine native Windows-Anwendung verwenden;
dafür native Installation oder Netzwerkdrucker einsetzen.

## 2. Docker LAN: DHCP, DNS, TFTP/PXE und Routing

Nur für Linux-Docker-Hosts. DHCP-Broadcasts und echte Router-Funktion benötigen das Host-Netz. Deshalb läuft ausschließlich der separate `mini-services`-Container mit `network_mode: host`.

Er wird **nicht** mit `privileged: true` gestartet. Nach `cap_drop: ALL` erhält er:

- `DAC_OVERRIDE`, ausschließlich damit der getrennte Worker auf das gemeinsam gemountete State-Volume zugreifen kann; das Image-Dateisystem bleibt read-only
- `NET_BIND_SERVICE` für DNS/DHCP/TFTP-Ports
- `NET_RAW` für DHCP-/Netzwerkfunktionen
- `NET_ADMIN` für Interface-, Routing- und nftables-Funktionen

Zusätzlich gelten `no-new-privileges` und ein read-only Root-Filesystem. Der Webcontainer bleibt davon getrennt.

Start:

```bash
docker compose --env-file deploy/docker/.env \
  -f deploy/docker/compose.yaml \
  -f deploy/docker/compose.lan.yaml \
  up -d --build
```

Vor Aktivierung in der Admin-Oberfläche:

```bash
ip -br address
ip route
sudo ss -lntup | grep -E ':(53|67|69)\b' || true
```

Die LAN-Schnittstelle muss eindeutig gewählt werden. Auf demselben Segment darf nur ein autoritativer DHCP-Server für denselben Adressbereich aktiv sein.

### Routing/NAT im Docker-LAN-Modus

IPv4-Forwarding ist eine Host-Kernel-Einstellung und sollte dauerhaft auf dem Docker-Host aktiviert werden:

```bash
echo 'net.ipv4.ip_forward=1' | sudo tee /etc/sysctl.d/99-simpleoffice-router.conf
sudo sysctl --system
```

Danach Routing/NAT in SimpleOffice aktivieren. Der Worker verwaltet eigene nftables-Tabellen und soll fremde Firewall-Tabellen nicht ersetzen. Auf Hosts mit vorhandener Router-, Firewall-, Kubernetes- oder Container-Gateway-Funktion Regeln vorher prüfen.

### Host-Firewall

Das Debian-Paket aktiviert den Socket `simpleoffice-firewall-agent.socket`.
Nur der Mini-Services-Worker erhält über die zusätzliche systemd-Gruppe Zugriff
auf diesen Socket; der Webprozess bleibt unprivilegiert.

Unter **Mini Services → Firewall** werden UFW oder firewalld automatisch
ausgelesen. Änderungen erfolgen ausschließlich als 20-Sekunden-Test mit
vorbereitetem Rollback. SimpleOffice aktiviert keine zuvor deaktivierte Firewall.
Sind UFW und firewalld gleichzeitig aktiv, sind Schreibaktionen gesperrt.

Status und Agent-Protokoll:

```bash
systemctl status simpleoffice-firewall-agent.socket
journalctl -u simpleoffice-firewall-agent.service
```

Details: [Linux-Firewall](FIREWALL.md).

### Portkonflikte

DNS braucht TCP/UDP 53, DHCPv4 UDP 67 und TFTP UDP 69. `systemd-resolved`, dnsmasq, libvirt oder vorhandene DHCP-Dienste können diese Ports belegen. Nicht blind abschalten: zuerst feststellen, welcher Prozess den Port nutzt und welche Folgen das Abschalten hätte.

### Optionaler Connectivity Relay

Für WebRTC hinter NAT kann auf einem bewusst öffentlich erreichbaren Knoten
`coturn` installiert und unter **Mini Services → Connectivity Relay** aktiviert
werden. TURN bleibt standardmäßig aus. SimpleOffice öffnet keine Firewall oder
Portweiterleitung. Freigegeben werden müssen nur die tatsächlich konfigurierten
TURN-/TLS- und Relay-Ports.

Ein vorhandener authentifizierter HTTPS-CONNECT-Proxy kann zusätzlich für
explizit erlaubte TCP-Ziele wie SSH verwendet werden. Es gibt keinen globalen
Proxy und keine Wildcard-Zielliste. Details: [Connectivity Relay](CONNECTIVITY_RELAY.md).

## 3. Linux-VM

Für den vollständigen Funktionsumfang ist eine Debian-/Ubuntu-VM die robusteste Variante. Für Web/Federation reicht auch eine NAT-NIC. Für DHCP/PXE/Routing muss die relevante virtuelle Netzwerkkarte als **Bridge/External Network** direkt mit dem LAN verbunden sein; Hypervisor-NAT reicht für DHCP-Broadcasts nicht aus.

Empfohlen:

1. Debian 12/13 oder aktuelle Ubuntu LTS, 2 vCPU, 2–4 GB RAM und ausreichend Dokumentenspeicher.
2. Feste LAN-IP bzw. feste DHCP-Reservierung.
3. Für Mini Services eine gebridgte NIC verwenden.
4. Das Debian-Paket aus dem Abschnitt „Native Installation“ installieren.
5. Web zunächst nur auf `127.0.0.1:8080` belassen und per HTTPS-Reverse-Proxy veröffentlichen.
6. Firewall nur für tatsächlich benötigte Dienste öffnen.
7. `simpleoffice-mini-services.service` kontrollieren und die einzelnen LAN-Dienste erst danach in der Admin-Oberfläche aktivieren.

Für Router-Betrieb sind zwei virtuelle NICs sinnvoll: eine LAN-NIC und eine WAN/Uplink-NIC. Vor NAT die erkannte interne und externe Schnittstelle kontrollieren.

Eine kompakte VM-Checkliste liegt zusätzlich unter `deploy/vm/README.md`.

## 4. Native Debian/Ubuntu-Installation

Das Repository enthält ein installierbares Debian-Paket mit eigenem Benutzer, Venv, persistentem State und getrennten systemd-Units.

Build-Abhängigkeiten:

```bash
./build-dep.sh
```

Client bauen:

```bash
cp packaging/build-client.local.sh.example packaging/build-client.local.sh
$EDITOR packaging/build-client.local.sh
bash packaging/build-client.sh
```

Lizenz-Master/Server entsprechend mit `packaging/build-server.sh` bauen.

Installation:

```bash
sudo apt install ./dist/packages/simpleoffice4me-client_*.deb
sudo systemctl enable --now simpleoffice4me
sudo systemctl enable --now simpleoffice-mini-services
```

Status und Logs:

```bash
systemctl status simpleoffice4me simpleoffice-mini-services
journalctl -u simpleoffice4me -f
journalctl -u simpleoffice-mini-services -f
```

Der Webprozess läuft als `simpleoffice` ohne privilegierte Netzwerkrechte. Nur `simpleoffice-mini-services.service` erhält nativ `CAP_NET_BIND_SERVICE`, `CAP_NET_RAW` und `CAP_NET_ADMIN`.

Laufzeitdaten liegen unter `/var/lib/simpleoffice4me`, die Laufzeitkonfiguration unter `/etc/simpleoffice4me/simpleoffice.env`. Paketupdates löschen die Instanzdaten nicht. Siehe auch `deploy/install/README.md` und `packaging/README-system-package.md`.

## Reverse Proxy

Bei einem externen TLS-Proxy:

```ini
SIMPLEOFFICE_HOST=127.0.0.1
SIMPLEOFFICE_PORT=8080
SIMPLEOFFICE_TRUSTED_PROXY_HOPS=1
```

Nur 80/443 werden aus dem Internet erreichbar gemacht. Federation nutzt dieselbe HTTPS-Basis-URL.

## Backup und Update

Vor Updates mindestens `/var/lib/simpleoffice4me` sichern. Bei Docker das Volume sichern; bei VM/nativ zusätzlich sind VM-Snapshots möglich. Ein Snapshot ersetzt kein Backup auf einem anderen Datenträger.

Nach Updates:

```bash
# Docker
docker compose -f deploy/docker/compose.yaml ps

# VM/nativ
systemctl --no-pager --full status simpleoffice4me simpleoffice-mini-services
```

Danach im Webinterface Federation-Peers, Drucker und bei Nutzung der Mini Services DHCP-/DNS-/TFTP-Status kontrollieren.

### GitHub-Vorschau ohne stabiles Release

Nur für einen vollständig gebauten, geprüften Commit aus `main` starten.
Unter **Actions → Project preview release → Run workflow** den Branch `main`
wählen. Der manuelle Lauf hat keine Eingabeparameter und bereitet nur
Prüfarbeitsartefakte vor; er legt weder ein GitHub-Release noch ein Tag an.
Er verwendet die SHA des ausgewählten `main`-Standes zum Startzeitpunkt;
Feature-Branches und Tags werden abgelehnt.

Für eine Veröffentlichung einen neuen Branch
`preview-release/<vollständige Commit-SHA>` **auf genau diesem Commit**
anlegen. Diese explizite Branch-Erstellung löst die Veröffentlichung nach
erfolgreicher Prüfung aus. Der manuelle Lauf ist eine Probe, keine Übernahme
derselben APK: Der Veröffentlichungslauf signiert eine eigene Datei. APK-
Abnahmen daher dem tatsächlichen Lauf und Datei-Hash zuordnen. Ein normaler
Feature-Branch wie `feat/project-preview-release` löst sie nicht aus. Der
Workflow sammelt freigegebene Windows-, Linux-, macOS-, Debian- und
OCI-Artefakte aus erfolgreichen Main-Builds desselben Commits, baut die
regulär signierte ARM64-APK und prüft Signatur, App-ID, Prüfsumme und
SMS-Berechtigungen vor der Veröffentlichung.

Das GitHub-Prerelease `preview-<12 Zeichen der Commit-SHA>` enthält
Direktdownloads, Prüfsummen, das validierte Komponentenverzeichnis (SBOM)
und den festen Container-Digest. Der Workflow
behält `latest` und die stabilen Versionstags unverändert. Fehlt ein Build,
die Signatur oder ein Paket, wird kein unvollständiges Release veröffentlicht.
Ein abgebrochener Upload kann einen unveröffentlichten GitHub-Entwurf
hinterlassen; diesen prüfen, nicht still ersetzen. Die App-ID und der
Android-Update-Schlüssel bleiben gleich. Die gemeinsame Signaturstrecke
für stabile APK und Vorschau berechnet den `versionCode` anhand derselben
UTC-Uhr, nicht anhand zweier Workflow-Zähler. Reguläre Releases nach einer
Vorschau müssen auf einem Main-Stand mit diesem Schema gebaut werden.
Historische APKs lassen sich nicht als Downgrade darüber installieren.
Vor der ersten Veröffentlichung die tatsächliche installierte Updatefolge
mit Testdaten separat abnehmen.

## Sicherheitsgrenze

Docker wird absichtlich nicht pauschal mit `--privileged` betrieben. Web/Federation benötigen diese Rechte nicht. Nur der getrennte Netzwerkworker erhält die dokumentierten Capabilities. Wer `--privileged` verwendet, erweitert Angriffsfläche und Verantwortung erheblich und verlässt die unterstützte Standardkonfiguration.
# Einheitlicher Start der Mini Services

Im Repository startet `./start.sh` die Webanwendung und den bestehenden
Mini-Services Worker. `start.bat` verwendet unter Windows denselben Launcher.
Es werden nur konfigurierte Netzwerkdienste aktiviert; DHCP, DNS, TFTP und
Routing/NAT bleiben zunächst ausgeschaltet. SIP wählt eine private lokale
Adresse, andernfalls Loopback. Vorhandene DHCP-Server oder Firewallregeln anderer
Anwendungen werden nicht automatisch abgeschaltet.

```sh
./start.sh status
./start.sh stop
./start.sh restart
./start.sh mini-services
./start.sh mini-services status
./start.sh mini-services restart
./start.sh mini-services stop
./start.sh mini-services --config /pfad/instance/mini-services.json
```

Start/Restart laufen im Vordergrund. Status/Stop und der reine Netzwerkworker
benötigen keine Paketinstallation. Der Worker verwendet ausschließlich die
Python-Standardbibliothek. `start2.sh` bleibt als Weiterleitung kompatibel.
`restart.sh` erhält weiter seine Bedeutung „nur zuvor laufende Dienste starten“.
Die Windows-Entsprechung lautet beispielsweise `start.bat mini-services status`.

`SIMPLEOFFICE_MINI_SERVICES_AUTOSTART=0` unterdrückt den vom Web-Launcher
gestarteten Worker. Die ausgelieferte systemd-Webunit setzt diesen Schalter,
da die eigene Mini-Services-Unit die benötigten Capabilities besitzt. Auch die
Docker-Rollen `web` und `error-relay` starten keinen zusätzlichen Netzwerkworker.
Stop des Webprozesses beendet nur seinen eigenen Worker. Ein exklusiver,
vom Betriebssystem freigegebener Lock verhindert doppelte Worker auch nach
Abstürzen. Bei eigenen Konfigurationspfaden für CLI-Befehle denselben Pfad
angeben; PID-Dateien liegen daneben unter `run`.

Bei `mini-services status` bedeutet Exitcode 3: kein aktuell laufender Worker.
Ein laufender Worker mit fehlerhaftem Teildienst meldet `degraded` und dessen
strukturierten Fehler. Nach 30 Sekunden ohne Heartbeat ist Status `unavailable`.
Es erfolgt keine automatische Rechteerhöhung. Privilegierte Ports und NAT
benötigen bewusst eingerichtete Systemrechte; Audio benötigt eine erreichbare
Benutzersitzung mit den bereits dokumentierten Audiowerkzeugen.
## Mini-Service-Handbücher

Einheitlicher Betrieb, Konfigurationspfade, API, Recovery und die Service-Handbücher
sind unter [Mini Services](MINI_SERVICES.md) zusammengeführt. Die untenstehenden
Deployment-Varianten verwenden weiterhin dieselben Worker und Startbefehle.

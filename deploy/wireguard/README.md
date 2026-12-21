# SimpleOffice per WireGuard erreichbar machen

Dieser ausdrücklich gestartete Linux-Containerbetrieb verbindet SimpleOffice als WireGuard-Client. Die Anwendung und der Tunnel teilen sich einen **isolierten Container-Netzwerkraum**. Im VPN ist die Anwendung unter der Adresse aus **Address** und den ausdrücklich freigegebenen TCP-Ports erreichbar. Es gibt keine veröffentlichte Host-Portzuordnung, kein Host-Netzwerk, keine Änderung an Host-Routen oder DNS und keinen Container-Socket. Die normalen SimpleOffice-Anmeldungen und Dienstberechtigungen gelten unverändert.

## 1. Profil und VPN-Gegenstelle vorbereiten

- Rootful Docker Compose auf Linux, mit WireGuard-Kernelunterstützung und nftables-Unterstützung auf dem Host. Nur der Tunnel-Container bekommt `NET_ADMIN` in seinem eigenen Namespace; der App-Container bekommt diese Berechtigung nicht. Keine pauschale Privilegierung. Für Podman nur mit einem Compose-Provider verwenden, der geteilten Netzwerkraum und Health-Startreihenfolge unterstützt; Podman rootless ist nicht freigegeben.
- Einen eigenen Peer mit der **VPN-IP von SimpleOffice** auf der Gegenstelle eintragen. Im Beispiel ist das `10.77.0.2/32`. Wenn andere Peers zugreifen sollen, müssen sie diese Adresse erreichen dürfen; die Gegenstelle muss den Verkehr entsprechend zwischen den berechtigten Peers weiterleiten. Die App richtet die Gegenstelle nicht um.
- Eine separate Bereitstellungskopie der Clientdatei dem Root-Konto des rootful Container-Hosts zuordnen und auf Modus 0600 belassen (bei User-Namespace-Remapping entsprechend Container-Root). Die ursprüngliche Datei nicht ändern. Kein Git und keine Weitergabe im Chat. Der Container kann und soll gewöhnliche Dateirechte nicht umgehen. Diese erste Stufe unterstützt ein IPv4-Split-Tunnel-Profil mit genau einem Peer, expliziten Präfixen und einem IPv4-Endpoint bzw. DNS-Namen mit IPv4. Keine Default-Route, kein DNS-Wechsel, keine unbekannten Anweisungen oder Hooks. Ohne Vorgabe hält der Client die NAT-Zuordnung mit 25 Sekunden Keepalive offen; ein ausdrücklich gesetzter Wert einschließlich 0 wird erhalten.

```ini
[Interface]
Address = 10.77.0.2/32
PrivateKey = <lokaler WireGuard-Clientschlüssel>

[Peer]
PublicKey = <öffentlicher Schlüssel der Gegenstelle>
Endpoint = vpn.example.invalid:51820
AllowedIPs = 10.77.0.0/24
```

Der Endpoint selbst darf nicht in diesen Tunnelpräfixen liegen.

## 2. Bewusst starten und prüfen

Im Repository ausgeführt. Die Versions-ID des Container-Images durch die überprüfte Version ersetzen. `8080` schaltet nur den SimpleOffice-Webdienst frei. Für zusätzliche TCP-Dienste im selben Netzwerkraum die Ports ausdrücklich aufzählen und den betreffenden Dienst separat in SimpleOffice aktivieren. Neue Dienste werden nicht automatisch freigeschaltet.

```sh
export SIMPLEOFFICE_WG_PROFILE=/absoluter/pfad/wg-client.conf
export SIMPLEOFFICE_APP_IMAGE=ghcr.io/jenskapitza/simpleoffice4me:sha-DEINCOMMIT
export SIMPLEOFFICE_VPN_TCP_PORTS=8080
docker compose -p simpleoffice-vpn -f deploy/wireguard/compose.yaml up -d --build
```

In einem berechtigten VPN-Peer `http://10.77.0.2:8080` öffnen. Die unverschlüsselte HTTP-Anwendung liegt hier innerhalb des WireGuard-Tunnels; zusätzliche App-seitige HTTPS-Konfiguration kann nötig sein, wenn die Oberfläche Browser-Funktionen mit sicherem Origin erfordert. Der Tunnelstatus „konfiguriert“ zählt **nicht** als erfolgreicher Handshake. Den Handshake bei Bedarf prüfen, ohne Schlüssel auszugeben: `docker compose -p simpleoffice-vpn -f deploy/wireguard/compose.yaml exec -T wireguard wg show wg0 latest-handshakes`.

Dies ist bewusst eine **separate Instanz mit eigenem Datenvolume**. Eine bestehende Installation wird nicht automatisch umgezogen oder mit derselben SQLite-Datei parallel gestartet. Stoppen: `docker compose -p simpleoffice-vpn -f deploy/wireguard/compose.yaml down` (ohne `-v`, damit die Daten bleiben). Beim normalen Stop entfernt der Tunnel-Container seine Schnittstelle; bis zum Abbau des gemeinsamen Netzwerkraums bleiben die Eingangsregeln geschlossen. Nach einem erzwungenen Abbruch immer beide Dienste gemeinsam herunterfahren, bevor sie neu gestartet werden.

## DHCP/PXE

WireGuard tunnelt IP, aber kein Ethernet und keine lokalen DHCP-Broadcasts. PC ohne IP im Ziel-LAN sieht diesen Tunnel nicht. Für ein entferntes LAN bleibt DHCP dort oder ein **DHCP-Relay** am ausdrücklich ausgewählten LAN leitet an einen passenden Server durch den Tunnel weiter. Diese Bereitstellung aktiviert weder UDP 67/68 noch DHCP, Relay oder TFTP und leitet keine IPv4-Pakete zwischen Netzwerksegmenten weiter. Nach Zuteilung einer IP sind erreichbare HTTP-/iPXE-Bootdateien ein eigener Dienstpfad. [WireGuard-Netzwerkmodell](https://www.wireguard.com/netns/) · [DHCP nach RFC 2131](https://www.rfc-editor.org/rfc/rfc2131).

## Nachweise und Grenzen

Synthetische Unit-Tests: `python -m unittest discover -s tests -p test_wireguard_container.py -v`. Der optionale Ende-zu-Ende-Test `tools/smoke_simpleoffice_wireguard.sh <lokales geprüftes App-Image>` benötigt rootful Docker Compose und den WireGuard-Kerneltreiber. Er erzeugt nur Wegwerfschlüssel und isolierte Container, prüft Login über die Tunnel-IP, blockierte Verbindungen und den Stop. Keine Aktivierung aus der Admin-Oberfläche, keine Windows-/Android-Integration und kein Test im echten LAN. Die Python-Tests allein belegen keinen Handshake und keinen laufenden Container.

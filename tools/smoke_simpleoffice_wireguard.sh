#!/usr/bin/env bash
# Run only on a disposable Linux Docker host with the WireGuard kernel driver.
set -euo pipefail

if [[ $# != 1 ]]; then
    echo "Usage: bash tools/smoke_simpleoffice_wireguard.sh <local SimpleOffice image>" >&2
    exit 64
fi
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
docker image inspect "$1" >/dev/null
docker compose version >/dev/null
umask 077
scratch="$(mktemp -d)"
project="simpleoffice-wg-smoke-${scratch##*.}"
project="${project,,}"
export SIMPLEOFFICE_APP_IMAGE="$1" SIMPLEOFFICE_VPN_TCP_PORTS=8080
export SIMPLEOFFICE_WG_PROFILE="$scratch/client.conf"
export WG_PEER_PROFILE="$scratch/server.conf"
export WG_SMOKE_IMAGE="$project-wireguard"
compose() {
    docker compose -p "$project" -f "$root/deploy/wireguard/compose.yaml" -f "$scratch/smoke.yaml" "$@"
}
cleanup() {
    compose down -v >/dev/null 2>&1 || true
    docker image rm "$WG_SMOKE_IMAGE" >/dev/null 2>&1 || true
    rm -rf -- "$scratch"
}
trap cleanup EXIT

docker build -t "$WG_SMOKE_IMAGE" "$root/deploy/wireguard" >/dev/null

docker run --rm --network none --entrypoint wg "$WG_SMOKE_IMAGE" genkey > "$scratch/peer.key"
docker run --rm --network none --entrypoint wg "$WG_SMOKE_IMAGE" genkey > "$scratch/office.key"
peer_public="$(docker run --rm -i --network none --entrypoint wg "$WG_SMOKE_IMAGE" pubkey < "$scratch/peer.key")"
office_public="$(docker run --rm -i --network none --entrypoint wg "$WG_SMOKE_IMAGE" pubkey < "$scratch/office.key")"
cat > "$SIMPLEOFFICE_WG_PROFILE" <<EOF
[Interface]
Address = 10.77.0.2/32
PrivateKey = $(cat "$scratch/office.key")
[Peer]
PublicKey = $peer_public
Endpoint = peer:51820
AllowedIPs = 10.77.0.0/24
PersistentKeepalive = 2
EOF
cat > "$WG_PEER_PROFILE" <<EOF
[Interface]
PrivateKey = $(cat "$scratch/peer.key")
ListenPort = 51820
[Peer]
PublicKey = $office_public
AllowedIPs = 10.77.0.2/32
EOF
rm -- "$scratch/office.key" "$scratch/peer.key"
# Only synthetic bind-mounted files: container root has NET_ADMIN, not DAC override.
sudo chown 0:0 -- "$SIMPLEOFFICE_WG_PROFILE" "$WG_PEER_PROFILE"

cat > "$scratch/smoke.yaml" <<'YAML'
services:
  wireguard:
    image: ${WG_SMOKE_IMAGE}
    depends_on:
      peer:
        condition: service_started
  peer:
    image: ${WG_SMOKE_IMAGE}
    cap_drop: [ALL]
    cap_add: [NET_ADMIN]
    security_opt: [no-new-privileges:true]
    volumes:
      - type: bind
        source: ${WG_PEER_PROFILE}
        target: /run/profile/wg.conf
        read_only: true
    entrypoint:
      - /bin/sh
      - -eu
      - -c
      - |
        ip link add wg0 type wireguard
        wg setconf wg0 /run/profile/wg.conf
        ip -4 address add 10.77.0.1/24 dev wg0
        ip link set wg0 up
        exec sleep infinity
networks:
  default:
    internal: true
YAML

if ! compose up -d --wait --wait-timeout 90; then
    compose logs --no-color --tail=30 wireguard >&2 || true
    exit 1
fi
compose exec -T peer python -c '
from urllib.request import build_opener, ProxyHandler
from time import sleep
opener = build_opener(ProxyHandler({}))
for _ in range(30):
    try:
        with opener.open("http://10.77.0.2:8080/auth/login", timeout=2) as page:
            assert page.status == 200 and b"SimpleOffice" in page.read()
        break
    except OSError:
        sleep(1)
else:
    raise SystemExit("SimpleOffice login not reachable through WireGuard")
'
compose exec -d wireguard python -m http.server 8081 --bind 0.0.0.0
compose exec -T wireguard python -c '
import socket
from time import sleep
for _ in range(20):
    try:
        with socket.create_connection(("127.0.0.1", 8081), timeout=1):
            break
    except OSError:
        sleep(.2)
else:
    raise SystemExit("Check listener was not active")
'
compose exec -T peer python -c '
import socket
for host, port in (("wireguard", 8080), ("10.77.0.2", 8081)):
    try:
        with socket.create_connection((host, port), timeout=2):
            raise SystemExit("An unapproved ingress path was reachable")
    except TimeoutError:
        pass
'
compose stop wireguard
compose exec -T peer python -c '
import socket
try:
    with socket.create_connection(("10.77.0.2", 8080), timeout=2):
        raise SystemExit("The office remained reachable after stopping the tunnel")
except OSError:
    pass
'
echo "simpleoffice_wireguard_container=pass"

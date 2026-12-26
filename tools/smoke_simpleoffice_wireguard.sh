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
export SIMPLEOFFICE_APP_IMAGE="$1" SIMPLEOFFICE_VPN_TCP_PORTS=8080,8082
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
verify_login() {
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
}
verify_login
# An allowlisted TCP port is not a running service. A refusal proves the
# packet reached the unbound port instead of silently timing out.
compose exec -T peer python -c '
import socket
try:
    with socket.create_connection(("10.77.0.2", 8082), timeout=2):
        raise SystemExit("Allowed but unbound port unexpectedly had a listener")
except ConnectionRefusedError:
    pass
'
# Use fixed synthetic tokens, not file-serving processes or private files.
start_test_listeners() {
for port in 8081 8082; do
    compose exec -d wireguard python -c '
import socket, sys
with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", int(sys.argv[1])))
    listener.listen()
    while True:
        connection, _ = listener.accept()
        with connection:
            try:
                connection.sendall(b"synthetic\n")
            except OSError:
                pass
' "$port"
done
compose exec -T wireguard python -c '
import socket
from time import sleep
for port in (8081, 8082):
    for _ in range(20):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1) as conn:
                assert conn.makefile("rb").readline(32) == b"synthetic\n"
            break
        except OSError:
            sleep(.2)
    else:
        raise SystemExit("Check listener was not active")
'
# An active UDP listener at the same numeric port must not inherit the TCP rule.
compose exec -d wireguard python -c '
import socket
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
    listener.bind(("0.0.0.0", 8082))
    while True:
        data, address = listener.recvfrom(32)
        if data == b"synthetic-udp":
            listener.sendto(b"synthetic-udp", address)
'
compose exec -T wireguard python -c '
import socket
from time import sleep
for _ in range(20):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(.3)
        client.sendto(b"synthetic-udp", ("127.0.0.1", 8082))
        try:
            assert client.recv(32) == b"synthetic-udp"
            break
        except TimeoutError:
            sleep(.2)
else:
    raise SystemExit("Synthetic UDP listener was not active")
'
}
start_test_listeners
verify_extra_tcp() {
    compose exec -T peer python -c '
import socket
with socket.create_connection(("10.77.0.2", 8082), timeout=2) as conn:
    assert conn.makefile("rb").readline(32) == b"synthetic\n"
'
}
verify_extra_tcp
verify_denied_ingress() {
    compose exec -T peer python -c '
import socket
for host, port in (("wireguard", 8080), ("10.77.0.2", 8081)):
    try:
        with socket.create_connection((host, port), timeout=2):
            raise SystemExit("An unapproved ingress path was reachable")
    except TimeoutError:
        pass
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
    client.settimeout(2)
    client.sendto(b"synthetic-udp", ("10.77.0.2", 8082))
    try:
        client.recv(32)
        raise SystemExit("UDP unexpectedly inherited the TCP allowlist")
    except TimeoutError:
        pass
'
}
verify_denied_ingress
bridge_ip="$(compose exec -T wireguard python -c '
import json, subprocess
print(next(a["local"] for a in json.loads(
    subprocess.check_output(["ip", "-4", "-j", "addr", "show", "dev", "eth0"])
)[0]["addr_info"] if a["family"] == "inet"))
')"
compose stop wireguard
compose exec -T peer python -c '
import socket, sys
for host in ("10.77.0.2", sys.argv[1]):
    try:
        with socket.create_connection((host, 8080), timeout=2):
            raise SystemExit("The office remained reachable after stopping the tunnel")
    except OSError:
        pass
' "$bridge_ip"
# Restart both services in a new shared namespace; no persistent state removed.
compose down
compose up -d --wait --wait-timeout 90
verify_login
start_test_listeners
verify_extra_tcp
verify_denied_ingress
compose stop wireguard
compose exec -T peer python -c '
import socket
try:
    with socket.create_connection(("10.77.0.2", 8080), timeout=2):
        raise SystemExit("The office remained reachable after stopping the restarted tunnel")
except OSError:
    pass
'
echo "simpleoffice_wireguard_container=pass"

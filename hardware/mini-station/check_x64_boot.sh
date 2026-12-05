#!/usr/bin/env bash
# Boot a disposable copy with UEFI, no network and no login credentials.
set -euo pipefail
image="$(realpath -e -- "${1:?pass the compressed x64 test image}")"
[[ -f "$image" && "$(basename -- "$image")" == simpleoffice-ministation-trixie-amd64-test.img.xz ]]
work="$(mktemp -d)"
vm=""
cleanup() {
  if [[ -n "$vm" ]]; then
    kill "$vm" 2>/dev/null || true
    wait "$vm" 2>/dev/null || true
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
xz --decompress --stdout -- "$image" > "$work/disk.raw"
cp -- /usr/share/OVMF/OVMF_VARS_4M.fd "$work/vars.fd"
printf '%s\n' 'instance-id: simpleoffice-ci-boot' 'local-hostname: simpleoffice-ci' > "$work/meta-data"
cat > "$work/user-data" <<'CLOUD'
#cloud-config
users: []
ssh_pwauth: false
disable_root: true
runcmd:
  - - /bin/bash
    - -eu
    - -c
    - |
      systemctl is-active --quiet simpleoffice-scanstation-health.service
      [[ "$(systemctl is-enabled cockpit.socket || true)" == masked ]]
      [[ -z "$(ss -H -ltn 'sport = :9090')" ]]
      dpkg-query -W -f='${db:Status-Status}\n' cockpit | grep -Fx installed
      python3 -c 'import json; d=json.load(open("/run/simpleoffice-scanstation/state.json")); assert (d["arch"], d["image_profile"], d["image_model_match"], d["state"]) == ("x86_64", "trixie-amd64-test", "target", "unpaired")'
      # Exercise explicit Cockpit opt-in on this throwaway VM only. Trust
      # only its one-use certificate, with hostname verification still on.
      cert=/etc/cockpit/ws-certs.d/99-simpleoffice-ci.cert
      key=/etc/cockpit/ws-certs.d/99-simpleoffice-ci.key
      stop_cockpit() {
        systemctl stop cockpit.socket cockpit.service
        systemctl mask cockpit.socket
        rm -f -- "$cert" "$key"
      }
      trap 'stop_cockpit || true' EXIT
      umask 077
      install -d -m 0755 /etc/cockpit/ws-certs.d
      openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
        -noenc -days 1 -subj '/CN=simpleoffice-ci' -addext 'subjectAltName=IP:127.0.0.1' \
        -addext 'keyUsage=critical,digitalSignature,keyCertSign' \
        -keyout "$key" -out "$cert"
      chmod 0644 "$cert"
      systemctl unmask cockpit.socket
      systemctl start cockpit.socket
      python3 - "$cert" <<'PYGUEST'
      import http.client
      import json
      import ssl
      import sys
      import time

      context = ssl.create_default_context(cafile=sys.argv[1])
      deadline = time.monotonic() + 18
      while True:
          client = http.client.HTTPSConnection("127.0.0.1", 9090, context=context, timeout=3)
          try:
              client.request("GET", "/ping")
              response = client.getresponse()
              assert response.status == 200 and json.loads(response.read(4096))["service"] == "cockpit"
              break
          except (ConnectionError, http.client.RemoteDisconnected, TimeoutError):
              if time.monotonic() >= deadline:
                  raise
              time.sleep(0.25)
          finally:
              client.close()
      PYGUEST
      stop_cockpit
      trap - EXIT
      [[ "$(systemctl is-enabled cockpit.socket || true)" == masked ]]
      [[ -z "$(ss -H -ltn 'sport = :9090')" ]]
      printf '\nscanstation_x64_cockpit_https=pass\n' >/dev/ttyS0
      printf '\nscanstation_uefi_x64_boot=pass\n' >/dev/ttyS0
CLOUD
genisoimage -quiet -o "$work/seed.iso" -volid cidata -J -R "$work/user-data" "$work/meta-data"
timeout --kill-after=5s 240s qemu-system-x86_64 -machine q35 -accel tcg -m 1536 -smp 2   -nodefaults -display none -monitor none -serial "file:$work/serial.log" -nic none -no-reboot   -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd   -drive if=pflash,format=raw,file="$work/vars.fd"   -drive if=none,id=station,format=raw,file="$work/disk.raw"   -device virtio-blk-pci,drive=station,bootindex=1   -drive if=none,id=seed,format=raw,readonly=on,file="$work/seed.iso" \
  -device virtio-blk-pci,drive=seed &
vm=$!
for _ in {1..230}; do
  if [[ -f "$work/serial.log" ]] && grep -Fqx 'scanstation_uefi_x64_boot=pass' <(tr -d '\r' < "$work/serial.log" 2>/dev/null); then
    grep -Fqx 'scanstation_x64_cockpit_https=pass' <(tr -d '\r' < "$work/serial.log")
    echo 'Debian x64 UEFI boot: Mini-Station ready; Cockpit HTTPS works after opt-in and is closed again'
    exit 0
  fi
  kill -0 "$vm" 2>/dev/null || break
  sleep 1
done
# This is a throwaway guest with no credentials or real data.
if [[ -f "$work/serial.log" ]]; then tail -n 50 "$work/serial.log" >&2; fi
echo 'The x64 UEFI guest did not report a complete boot check' >&2
exit 1

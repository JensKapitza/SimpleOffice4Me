#!/usr/bin/env bash
# Boot a disposable copy with UEFI and no external network.
here="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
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
umask 077
ssh-keygen -q -t ed25519 -N '' -f "$work/accepted"
ssh-keygen -q -t ed25519 -N '' -f "$work/rejected"
python3 "$here/prepare_zero_seed.py" "$work/seed" --profile amd64 --enable-ssh \
  --user so4me-ci --public-key "$work/accepted.pub"
cat > "$work/guest.sh" <<'GUEST'
#!/usr/bin/env bash
set -euo pipefail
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
bash /run/simpleoffice-x64-seed-acceptance amd64
printf '\nscanstation_uefi_x64_boot=pass\n' >/dev/ttyS0
GUEST
# Instrument the throwaway seed only. The downloadable disk never receives keys.
python3 - "$work" "$here/armel_zero_seed_acceptance.sh" <<'PYGUESTSEED'
import json
from pathlib import Path
import sys
work = Path(sys.argv[1])
user_data = work / "seed/user-data"
marker, config = user_data.read_text("ascii").split("\n", 1)
data = json.loads(config)
files = {
    "/run/simpleoffice-test-accepted": work / "accepted",
    "/run/simpleoffice-test-rejected": work / "rejected",
    "/run/simpleoffice-x64-seed-acceptance": Path(sys.argv[2]),
    "/run/simpleoffice-x64-guest": work / "guest.sh",
}
for path, source in files.items():
    data["write_files"].append({"path": path, "owner": "root:root", "permissions": "0600",
                                "content": source.read_text("ascii")})
data["runcmd"].append(["/bin/bash", "/run/simpleoffice-x64-guest"])
user_data.write_text(marker + "\n" + json.dumps(data) + "\n", encoding="ascii")
PYGUESTSEED
genisoimage -quiet -o "$work/seed.iso" -volid cidata -J -R "$work/seed/user-data" "$work/seed/meta-data"
timeout --kill-after=5s 240s qemu-system-x86_64 -machine q35 -accel tcg -m 1536 -smp 2   -nodefaults -display none -monitor none -serial "file:$work/serial.log" -nic none -no-reboot   -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd   -drive if=pflash,format=raw,file="$work/vars.fd"   -drive if=none,id=station,format=raw,file="$work/disk.raw"   -device virtio-blk-pci,drive=station,bootindex=1   -drive if=none,id=seed,format=raw,readonly=on,file="$work/seed.iso" \
  -device virtio-blk-pci,drive=seed &
vm=$!
for _ in {1..230}; do
  if [[ -f "$work/serial.log" ]] && grep -Fqx 'scanstation_uefi_x64_boot=pass' <(tr -d '\r' < "$work/serial.log" 2>/dev/null); then
    grep -Fqx 'scanstation_x64_cockpit_https=pass' <(tr -d '\r' < "$work/serial.log")
    grep -Fqx 'simpleoffice_x64_cidata_public_key_login=pass' <(tr -d '\r' < "$work/serial.log")
    echo 'Debian x64 UEFI boot: Mini-Station ready; selected SSH key verified; Cockpit HTTPS works after opt-in and is closed again'
    exit 0
  fi
  if [[ -f "$work/serial.log" ]] && grep -q '^simpleoffice_x64_cidata_public_key_login_error=' "$work/serial.log"; then
    break
  fi
  kill -0 "$vm" 2>/dev/null || break
  sleep 1
done
# Do not print cloud-init output, which comes from a credentialed test seed.
if [[ -f "$work/serial.log" ]]; then grep -E '^(scanstation_|simpleoffice_x64_)' "$work/serial.log" >&2 || true; fi
echo 'The x64 UEFI guest did not report a complete boot check' >&2
exit 1

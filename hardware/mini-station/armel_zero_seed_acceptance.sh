#!/usr/bin/env bash
# Runs only inside the disposable offline ARMv6 CI guest, via the test seed.
set -euo pipefail
known=/run/simpleoffice-test-known-hosts
cleanup() { rm -f /run/simpleoffice-test-{accepted,rejected,known-hosts}; }
trap cleanup EXIT
umask 077
systemctl is-active --quiet ssh.service
[[ "$(systemctl is-enabled ssh.socket || true)" == masked ]]
[[ "$(systemctl is-enabled cockpit.socket || true)" == masked ]]
[[ -z "$(ip route show default)" && -z "$(ss -H -ltn 'sport = :9090')" ]]
/usr/sbin/sshd -T | grep -Fx 'passwordauthentication no'
/usr/sbin/sshd -T | grep -Fx 'permitrootlogin no'
/usr/sbin/sshd -T | grep -Fx 'disableforwarding yes'
# Read the host key off this same local guest, never from an unverified
# connection. Authentication exercises the public key in /home/so4me-ci.
awk '{print "127.0.0.1 " $1 " " $2}' /etc/ssh/ssh_host_ed25519_key.pub >"$known"
opts=(-F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o PreferredAuthentications=publickey
      -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$known" -o ConnectTimeout=8)
login="$(ssh "${opts[@]}" -i /run/simpleoffice-test-accepted so4me-ci@127.0.0.1 'id -un')"
[[ "$login" == so4me-ci ]]
if ssh "${opts[@]}" -i /run/simpleoffice-test-rejected so4me-ci@127.0.0.1 'exit 0' >/dev/null 2>&1; then
  exit 1
fi
printf '\nsimpleoffice_armel_cidata_public_key_login=pass\n' >/dev/ttyAMA0

#!/usr/bin/env bash
# Runs only inside a disposable offline CI guest, via the test seed.
set -euo pipefail
case "${1:-zero}" in
  zero) marker=simpleoffice_armel_cidata_public_key_login; serial=/dev/ttyAMA0 ;;
  amd64) marker=simpleoffice_x64_cidata_public_key_login; serial=/dev/ttyS0 ;;
  *) exit 2 ;;
esac
known=/run/simpleoffice-test-known-hosts
cleanup() { rm -f /run/simpleoffice-test-{accepted,rejected,known-hosts}; }
trap cleanup EXIT
umask 077
printf '\n%s_started\n' "$marker" >"$serial"
stage=service
trap 'printf "\n%s_error=%s\n" "$marker" "$stage" >"$serial"' ERR
systemctl is-active --quiet ssh.service
[[ "$(systemctl is-enabled ssh.socket || true)" == masked ]]
[[ "$(systemctl is-enabled cockpit.socket || true)" == masked ]]
[[ -z "$(ip route show default)" && -z "$(ss -H -ltn 'sport = :9090')" ]]
stage=password_policy
/usr/sbin/sshd -T | grep -Fx 'passwordauthentication no'
/usr/sbin/sshd -T | grep -Fx 'kbdinteractiveauthentication no'
stage=root_policy
/usr/sbin/sshd -T | grep -Fx 'permitrootlogin no'
stage=forwarding_policy
/usr/sbin/sshd -T | grep -Fx 'disableforwarding yes'
# Read the host key off this same local guest, never from an unverified
# connection. Authentication exercises the public key in /home/so4me-ci.
stage=pinned_host_key
awk '{print "127.0.0.1 " $1 " " $2}' /etc/ssh/ssh_host_ed25519_key.pub >"$known"
opts=(-F /dev/null -o BatchMode=yes -o IdentitiesOnly=yes -o PreferredAuthentications=publickey
      -o StrictHostKeyChecking=yes -o "UserKnownHostsFile=$known" -o ConnectTimeout=8)
stage=authorized_login
login="$(ssh "${opts[@]}" -i /run/simpleoffice-test-accepted so4me-ci@127.0.0.1 'id -un')"
[[ "$login" == so4me-ci ]]
stage=wrong_key_not_explicitly_rejected
if rejected="$(LC_ALL=C ssh "${opts[@]}" -i /run/simpleoffice-test-rejected so4me-ci@127.0.0.1 'exit 0' 2>&1)"; then
  printf '\n%s_error=wrong_key_accepted\n' "$marker" >"$serial"
  exit 1
fi
[[ "$rejected" == *'Permission denied (publickey).'* ]]
if [[ "${1:-zero}" == zero ]]; then
  stage=gpio_userspace
  runuser -u nobody -- /usr/bin/gpioinfo --version | grep -F 'libgpiod' >/dev/null
  runuser -u nobody -- /usr/bin/python3 -I -B -c     'import gpiod; from gpiod.line import Bias, Direction; assert callable(gpiod.request_lines); gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP, active_low=True)'
  printf '\nsimpleoffice_armel_gpio_v2_import=pass\n' >"$serial"
fi
printf '\n%s=pass\n' "$marker" >"$serial"

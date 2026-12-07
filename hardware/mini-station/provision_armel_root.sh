#!/usr/bin/env bash
# Called only during the isolated image build, never against a running Pi.
set -euo pipefail
disk_id="${1:?missing disk identifier}"
[[ $# -eq 1 && "$disk_id" =~ ^[0-9a-f]{8}$ && "$disk_id" != 00000000 ]]
[[ -f /.dockerenv || -f /run/.containerenv || -e /.simpleoffice-image-build ]]
[[ "$(dpkg --print-architecture)" == armel ]]
grep -Fx 'Components: main' /etc/apt/sources.list.d/debian.sources
sed -i 's/^Components: main$/Components: main non-free-firmware/' /etc/apt/sources.list.d/debian.sources
export DEBIAN_FRONTEND=noninteractive
[[ ! -L /usr/sbin/policy-rc.d ]]
printf '#!/bin/sh\nexit 101\n' >/usr/sbin/policy-rc.d
chmod 0755 /usr/sbin/policy-rc.d

mkdir -p /boot/firmware /etc/initramfs-tools/conf.d
printf 'PARTUUID=%s-02 / ext4 defaults 0 1\nPARTUUID=%s-01 /boot/firmware vfat defaults,umask=0077 0 2\n' \
  "$disk_id" "$disk_id" >/etc/fstab
# Include SD host and ext4 modules even when generated without a physical SD device.
printf 'MODULES=most\n' >/etc/initramfs-tools/conf.d/simpleoffice
apt-get update -o APT::Update::Error-Mode=any
apt-get install -y --no-install-recommends \
  systemd-sysv udev kmod initramfs-tools linux-image-rpi raspi-firmware \
  python3 micropython iproute2 iw wpasupplicant network-manager libglib2.0-bin \
  firmware-brcm80211 firmware-realtek firmware-atheros firmware-ath9k-htc firmware-mediatek \
  gstreamer1.0-tools gstreamer1.0-libcamera gstreamer1.0-plugins-base gstreamer1.0-plugins-good \
  libcamera-tools libcamera-ipa v4l-utils alsa-utils gpiod python3-libgpiod \
  cockpit openssh-server cloud-init sudo ca-certificates dosfstools e2fsprogs
test -x /usr/bin/gdbus

# Use the packaged Debian firmware hook so future kernel updates retain the same root.
printf '\nROOTPART=PARTUUID=%s-02\nCONSOLES="tty0 ttyAMA0,115200"\n' \
  "$disk_id" >>/etc/default/raspi-firmware
kernel=(/boot/vmlinuz-*-rpi)
[[ ${#kernel[@]} -eq 1 && -s "${kernel[0]}" ]]
abi="${kernel[0]#/boot/vmlinuz-}"
update-initramfs -u -k "$abi"
DEB_MAINT_PARAMS=configure /etc/kernel/postinst.d/z50-raspi-firmware "$abi"
for file in "vmlinuz-$abi" "initrd.img-$abi"; do
  cmp "/boot/$file" "/boot/firmware/$file"
done
for board in zero zero-w; do
  cmp "/usr/lib/linux-image-$abi/bcm2835-rpi-$board.dtb" "/boot/firmware/bcm2835-rpi-$board.dtb"
done
for file in bootcode.bin start.elf fixup.dat; do
  cmp "/usr/lib/raspi-firmware/$file" "/boot/firmware/$file"
done
grep -Fx "kernel=vmlinuz-$abi" /boot/firmware/config.txt
awk -v initrd="initrd.img-$abi" '$1=="initramfs" && $2==initrd {found=1} END{exit !found}' \
  /boot/firmware/config.txt
grep -Fw "root=PARTUUID=$disk_id-02" /boot/firmware/cmdline.txt

install -d /etc/ssh/sshd_config.d /etc/cloud/cloud.cfg.d
printf 'PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n' \
  >/etc/ssh/sshd_config.d/00-simpleoffice-local.conf
printf 'datasource_list: [NoCloud, None]\nnetwork: {config: disabled}\nssh_pwauth: false\ndisable_root: true\nssh_quiet_keygen: true\nno_ssh_fingerprints: true\nssh: {emit_keys_to_console: false}\n' \
  >/etc/cloud/cloud.cfg.d/90-simpleoffice-local.cfg
systemctl mask cockpit.socket ssh.socket ssh.service
passwd -l root
rm -f /etc/ssh/ssh_host_* /usr/sbin/policy-rc.d
: >/etc/machine-id
rm -f /var/lib/dbus/machine-id /var/lib/systemd/random-seed
ln -s /etc/machine-id /var/lib/dbus/machine-id
apt-get clean
rm -rf /var/lib/apt/lists/*

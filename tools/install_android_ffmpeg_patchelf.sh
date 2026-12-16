#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# This helper is for the disposable ubuntu-24.04 GitHub Actions runner only.
set -euo pipefail

if [[ "${GITHUB_ACTIONS:-}" != true ]] \
    || ! grep -Fxq 'ID=ubuntu' /etc/os-release \
    || ! grep -Fxq 'VERSION_CODENAME=noble' /etc/os-release \
    || [[ "$(dpkg --print-architecture)" != amd64 ]]; then
    echo 'Android FFmpeg patchelf provisioning requires the disposable Ubuntu 24.04 amd64 CI runner.' >&2
    exit 64
fi
root=$(cd -- "$(dirname -- "$0")" && pwd)
keyring=/usr/share/keyrings/ubuntu-archive-keyring.gpg
test -s "$keyring"
work=$(mktemp -d /tmp/simpleoffice-ffmpeg-apt.XXXXXXXX)
trap 'sudo -n /usr/bin/rm -rf -- "$work"' EXIT
# APT's _apt sandbox must be able to traverse these dedicated paths.
chmod 0755 -- "$work"
mkdir -m 0755 -- "$work/lists" "$work/archives"
install -m 0644 -- "$root/android_ffmpeg_ubuntu.sources" "$work/ubuntu.sources"

# Restrict both metadata refresh AND dependency resolution; never read the
# hosted runner's global source list, source fragments or old package lists.
apt_options=(
    -o "Dir::Etc::sourcelist=$work/ubuntu.sources"
    -o 'Dir::Etc::sourceparts=-'
    -o "Dir::State::lists=$work/lists"
    -o "Dir::Cache::archives=$work/archives"
    -o 'APT::Update::Error-Mode=any'
    -o 'Acquire::Retries=2'
    -o 'Acquire::AllowInsecureRepositories=false'
    -o 'Acquire::AllowDowngradeToInsecureRepositories=false'
    -o 'APT::Get::AllowUnauthenticated=false'
)
sudo -n /usr/bin/apt-get "${apt_options[@]}" update
sudo -n /usr/bin/apt-get "${apt_options[@]}" install -y --no-install-recommends patchelf
test "$(dpkg-query -W -f='${Status}' patchelf)" = 'install ok installed'
test "$(command -v patchelf)" = /usr/bin/patchelf
/usr/bin/patchelf --version

#!/usr/bin/env bash
set -euo pipefail

prepare_sources() {
  local source=$1 prepared
  shift
  if test -f "$source"; then
    prepared=$(mktemp "$RUNNER_TEMP/ubuntu-browser-sources.XXXXXX")
    python tools/ci_ubuntu_browser_sources.py "$@" "$source" > "$prepared"
    if ! cmp -s "$source" "$prepared"; then
      echo "Using the canonical Ubuntu archive instead of the regional runner mirror."
      sudo install -m 0644 "$prepared" "$source"
    fi
    rm -f "$prepared"
  fi
}

prepare_sources /etc/apt/sources.list.d/ubuntu.sources
prepare_sources /etc/apt/apt-mirrors.txt --mirror-list
printf '%s\n' 'Acquire::http::Timeout "12";' 'Acquire::https::Timeout "12";' 'Acquire::Retries "1";' \
  | sudo tee /etc/apt/apt.conf.d/99simpleoffice-browser-network >/dev/null

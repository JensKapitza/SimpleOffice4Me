#!/usr/bin/env bash
# Copy the generated, repository-controlled overlay without propagating
# temporary staging permissions to existing Debian directories.
set -euo pipefail
overlay="${1:?expected staging overlay}"
root="${2:?expected offline root directory}"
[[ $# -eq 2 && -d "$root" && ! -L "$root" && "$(realpath -- "$root")" != / ]]
[[ -d "$root/usr" && ! -L "$root/usr" && -d "$root/etc" && ! -L "$root/etc" ]]
[[ -d "$overlay/usr" && -d "$overlay/etc" ]]
umask 022
cp -R --no-preserve=mode,ownership -- "$overlay/usr/." "$root/usr/"
cp -R --no-preserve=mode,ownership -- "$overlay/etc/." "$root/etc/"
for directory in "$root" "$root/usr" "$root/etc" "$root/usr/lib/simpleoffice-scanstation"; do
  [[ "$(stat -c %a -- "$directory")" == 755 ]]
done

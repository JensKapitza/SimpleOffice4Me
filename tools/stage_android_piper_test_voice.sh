#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# CC0 Thorsten Scratch fixture. Only for disposable test APKs, never signed releases.
set -euo pipefail
fixture="${1:?fixture asset directory is required}"
mkdir -p "$fixture"
voice=de_DE-thorsten_scratch-medium.onnx
source="https://huggingface.co/Thorsten-Voice/Piper-Scratch/resolve/d3a970797980dbc61b50bba8852a1728426d46bc"
while read -r digest size file; do
    curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
        --max-time 180 --max-filesize "$size" --output "$fixture/$file" "$source/$file"
    [[ "$(wc -c < "$fixture/$file")" -eq "$size" ]]
    echo "$digest  $fixture/$file" | sha256sum --strict --check
done <<'SUMS'
96704e8b515096e84662182599e6c955eb3c5a10341b15619c18eff92ef83f75 63516051 de_DE-thorsten_scratch-medium.onnx
d5909431612ff35daa899ed89c26fffa0de037a64559a9e4aecd80c7fddb9c41 5033 de_DE-thorsten_scratch-medium.onnx.json
SUMS

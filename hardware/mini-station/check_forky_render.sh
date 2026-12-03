#!/usr/bin/env bash
# The X server, Plymouth daemon and terminal are private to the disposable container.
set -euo pipefail
echo "Starting private X11 server"
work="$(mktemp -d)"
daemon=
xserver=
cleanup() {
  local rc=$?
  if [[ $rc -ne 0 ]]; then
    tail -n 80 "$work/xvfb.log" "$work/plymouth.log" || true
  fi
  if [[ -n "$daemon" ]]; then
    timeout -k 1s 2s plymouth quit >/dev/null 2>&1 || true
    for _ in {1..10}; do
      kill -0 "$daemon" 2>/dev/null || break
      sleep 0.1
    done
    kill -KILL "$daemon" 2>/dev/null || true
    wait "$daemon" 2>/dev/null || true
  fi
  if [[ -n "$xserver" ]]; then
    kill -KILL "$xserver" 2>/dev/null || true
    wait "$xserver" 2>/dev/null || true
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
# No network, host X11 sockets or host devices are mounted into this container.
export DISPLAY=:99
Xvfb "$DISPLAY" -screen 0 800x600x24 -nolisten tcp -ac >"$work/xvfb.log" 2>&1 &
xserver=$!
display_ready=0
for _ in {1..15}; do
  if timeout -k 1s 0.5s xdpyinfo >/dev/null 2>&1; then display_ready=1; break; fi
  sleep 0.1
done
test "$display_ready" = 1
echo "Private X11 display ready; starting Plymouth fixture"
plymouthd --no-daemon --debug --debug-file="$work/plymouth.log" --mode=boot \
  --tty="$(tty)" --kernel-command-line='splash plymouth.ignore-serial-consoles' &
daemon=$!
ready=0
for _ in {1..16}; do
  if timeout -k 1s 0.5s plymouth --ping; then ready=1; break; fi
  sleep 0.1
done
test "$ready" = 1
echo "Plymouth daemon ready; requesting the theme"
timeout -k 1s 3s plymouth show-splash
# Wait for Plymouth's queued frame to be visible on the private X11 root window.
sleep 1
timeout -k 1s 3s xwd -root -silent -out "$work/screen.xwd"
timeout -k 1s 3s convert "$work/screen.xwd" "$work/screen.png"
echo "Screen captured; checking the theme pixels"
python3 - "$work/screen.png" <<'PY'
from pathlib import Path
import sys
from PIL import Image, ImageChops, ImageStat

theme = Path("/usr/share/plymouth/themes/simpleoffice-forky/forky-boot.png")
with Image.open(theme) as reference_file, Image.open(sys.argv[1]) as actual_file:
    reference, actual = reference_file.convert("RGB"), actual_file.convert("RGB")
    assert reference.size == actual.size == (800, 600), (reference.size, actual.size)
    error = sum(ImageStat.Stat(ImageChops.difference(reference, actual)).sum)
    black_error = sum(ImageStat.Stat(reference).sum)
    # Reject black/empty, text fallback, and rendering unrelated to the theme.
    assert black_error and error / black_error < 0.20, f"splash colour error ratio: {error / black_error:.3f}"
print("Forky artwork rendered at 800x600 using Plymouth's X11 display")
PY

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
# Capture only the disposable display, never a host session.
capture() {
  timeout -k 1s 3s xwd -root -silent -out "$work/$1.xwd"
  timeout -k 1s 3s convert "$work/$1.xwd" "$work/$1.png"
}

# Allow Plymouth to paint each queued event before checking the corresponding frame.
sleep 1
capture normal
message='SimpleOffice boot smoke test'
timeout -k 1s 3s plymouth display-message --text="$message"
sleep 0.5
capture message
timeout -k 1s 3s plymouth hide-message --text="$message"
sleep 0.5
capture cleared
echo "Screens captured; checking artwork and boot message lifecycle"
python3 - "$work" <<'PYTHON'
from pathlib import Path
import sys
from PIL import Image, ImageChops, ImageStat

theme = Path("/usr/share/plymouth/themes/simpleoffice-forky/forky-boot.png")
work = Path(sys.argv[1])


def rgb(path):
    with Image.open(path) as source:
        assert source.size == (800, 600), (path.name, source.size)
        return source.convert("RGB")


reference, normal = rgb(theme), rgb(work / "normal.png")
for label, box in (
    ("full frame", (0, 0, 800, 600)),
    ("upper edge", (0, 0, 800, 64)),
    ("fork engraving", (80, 391, 171, 458)),
):
    expected, actual = reference.crop(box), normal.crop(box)
    error = sum(ImageStat.Stat(ImageChops.difference(expected, actual)).sum)
    black_error = sum(ImageStat.Stat(expected).sum)
    ratio = error / max(1, black_error)
    # A whole-frame pass must not hide missing detail or an incorrect edge.
    assert black_error and ratio < 0.20, f"{label} colour error ratio: {ratio:.3f}"
print("Forky artwork, upper edge and engraving rendered at 800x600")

message_band = (0, 500, 800, 590)
visible, cleared = rgb(work / "message.png"), rgb(work / "cleared.png")
changed = ImageChops.difference(normal.crop(message_band), visible.crop(message_band))
assert sum(changed.convert("L").histogram()[64:]) >= 40, "boot message did not appear"
assert ImageChops.difference(normal, cleared).getbbox() is None, "clearing message did not restore artwork"
print("Synthetic boot message appeared and cleared back to the original artwork")
PYTHON

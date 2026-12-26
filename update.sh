#!/usr/bin/env bash
set -euo pipefail
ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
cd "$ROOT"
UPDATER_PYTHON="${PYTHON:-python3}"
if [ -x "$ROOT/.venv/bin/python" ]; then
  UPDATER_PYTHON="$ROOT/.venv/bin/python"
fi
WAS_RUNNING=0
SERVICE_STATUS=0
"$UPDATER_PYTHON" "$ROOT/tools/service_control.py" status --strict >/dev/null 2>&1 || SERVICE_STATUS=$?
case "$SERVICE_STATUS" in
  0)
    WAS_RUNNING=1
    "$ROOT/stop.sh" --strict
    SERVICE_STATUS=0
    "$UPDATER_PYTHON" "$ROOT/tools/service_control.py" status --strict >/dev/null 2>&1 || SERVICE_STATUS=$?
    if [ "$SERVICE_STATUS" -ne 3 ]; then
      echo "Update abgebrochen: Dienststopp nicht sicher bestätigt (Status $SERVICE_STATUS)." >&2
      exit 1
    fi
    ;;
  3) ;;
  *)
    echo "Update abgebrochen: Dienststatus unbekannt (Status $SERVICE_STATUS)." >&2
    exit 1
    ;;
esac
"$UPDATER_PYTHON" "$ROOT/tools/release_updater.py" --root "$ROOT"
if [ "$WAS_RUNNING" -eq 1 ]; then
  exec "$ROOT/start.sh" "$@"
fi
echo "Update abgeschlossen. SimpleOffice4Me war vorher gestoppt und bleibt gestoppt."

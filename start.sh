#!/usr/bin/env bash
# Linux/Termux starter. Owns only the local .venv in this project directory.
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
# Prefer an already installed, production-supported runtime.
if [ -z "${PYTHON:-}" ]; then
  PYTHON=python3
  for candidate in python3.14 python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" "$ROOT/simpleoffice_runtime_support.py" >/dev/null 2>&1; then
      PYTHON="$candidate"
      break
    fi
  done
fi
BOOTSTRAP_PYTHON="$PYTHON"
VENV="${SIMPLEOFFICE_VENV:-$ROOT/.venv}"
START_MODE=auto
VENV_EXPLICIT=0
IS_TERMUX=0
CHECK_SYSTEM=0
NATIVE_PM=""
DISTRO_NAME="Linux"
USE_SYSTEM_SITE_PACKAGES=0
NATIVE_PACKAGES_FOUND=0
STANDALONE=0
PIPER_TTS_VERSION="1.8.0"
RAPIDOCR_VERSION="3.10.0"
ONNXRUNTIME_VERSION="1.32.0"

usage() {
  cat <<'EOF'
SimpleOffice4Me starten

Befehle: start (Standard), status, stop, restart, cleanup,
         mini-services [start|status|stop|restart] [--config DATEI]
Einzeldienst: mini-services restart --service dns [--wait 5]
Aktionsstatus: mini-services status --service dns --operation ID
Audio/HTTP-Boot: mini-services status --service audio-output --username admin
Gerätesuche: mini-services scan --service audio-receiver --username admin
Status/Stop und der reine Mini-Worker installieren keine Pakete.

Optionen:
  --google-json DATEI         Google OAuth JSON-Datei (Web-Anwendung)
  --public-url URL            Öffentliche HTTPS-Basis-URL; überschreibt die JSON-Callback-URI
  --google-redirect-uri URL   Vollständige Google OAuth Callback-URL
  --secret-key-file DATEI     Datei mit dauerhaftem SimpleOffice-Session-Schlüssel
  --trusted-proxy-hops ANZAHL Anzahl vertrauenswürdiger Reverse-Proxies
  --host ADRESSE              Bind-Adresse (Standard: 127.0.0.1)
  --port PORT                 HTTP-Port (Standard: aus Ersteinrichtung)
  --global                    Auf allen Interfaces lauschen (0.0.0.0, inkl. LAN-Proxy; Firewall beachten!)
  --proxy-bind ADRESSE        LAN-Proxy-Bind-Adresse (Standard: gespeicherte Einstellung)
  --proxy-port PORT           LAN-Proxy-Port 1024-65535 (Standard: gespeicherte Einstellung)
  --proxy-public-host HOST    LAN-Proxy-TLS-Name bei Wildcard-Bind (DNS-Name oder private IP)
  --proxy-public-port PORT    LAN-Proxy-Anzeigeport 1-65535 (Standard: Proxy-Port)
  --threads ANZAHL            Waitress-Worker-Threads (Standard: 4)
  --channel-timeout SEKUNDEN  Leerlaufzeit einer Verbindung (Standard: 120)
  --reindex-osm               OSM-Index aus vorhandenem Download neu aufbauen
  --check-system              Systemwerkzeuge prüfen, ohne Serverstart/Installation
  --standalone                Python 3.14 unabhängig vom System herunterladen und verwenden
  --venv PFAD                 venv-Pfad (Standard: .venv im Projekt)
  setup                       venv einrichten/aktualisieren, ohne Serverstart
  run                         Vorhandene venv ohne Paketinstallation starten
  --help                      Diese Hilfe anzeigen

Beim Start werden unter Linux zuerst vorhandene/native Distribution-Pakete
verwendet. Unterstützt werden Termux pkg, apt, dnf/yum, pacman, apk und zypper.
Die gefundenen Python-Pakete werden vor dem Dependency-Install gegen die
SimpleOffice-Versionsanforderungen geprüft. Nur fehlende oder zu alte Pakete
fallen anschließend auf pip in der lokalen .venv zurück.

Der normale Webstart ergänzt fehlende optionale Wheels in der Projekt-.venv:
Piper, RapidOCR/ONNX Runtime und Paramiko/Invoke. Installationen verwenden nur
fertige Wheels, bauen also keine nativen Pakete aus Quellcode. Nicht passende
Plattformen überspringen diese Extras mit einer Warnung; Systemfunktionen wie
Tesseract bleiben verfügbar. Unter Termux bleiben native Pakete bei pkg und
SFTP nutzt weiterhin ./start-sftp.sh.

Native Paketinstallation kann mit SIMPLEOFFICE_NATIVE_PACKAGES=0 deaktiviert
werden. Eine vorhandene .venv wird nur dann neu erzeugt, wenn native Pakete
sonst durch ihre Isolation nicht sichtbar wären.

Optionale Wheels werden beim normalen Setup versucht. Das kann bei fehlender
Internetverbindung den Start verlängern. Deaktivieren:
  SIMPLEOFFICE_PIPER_INSTALL=0 ./start.sh
  SIMPLEOFFICE_OCR_INSTALL=0 ./start.sh
  SIMPLEOFFICE_SFTP_INSTALL=0 ./start.sh
Stimmenmodelle bleiben separat. Termux überspringt Piper/OCR-Wheels. run und
--check-system installieren keine Pakete.

Beispiele:
  ./start.sh --google-json /etc/simpleoffice/google-oauth.json \
    --public-url https://office.example.de --trusted-proxy-hops 1

Globaler Start (alle Interfaces, z. B. für das Heimnetz):
  ./start.sh --global --proxy-port 8443 --proxy-public-host office.meinnetz.de

  --global bindet Server und LAN-Proxy auf 0.0.0.0 (sonst nur
  Loopback/private Adressen). Bei Wildcard-Bind braucht der Proxy
  zusätzlich --proxy-public-host für seine TLS-Identität; ohne diese
  Angabe startet er nicht. Firewall-Zugriff auf vertrauenswürdige
  Netze beschränken! Ports unter 1024 brauchen Root-Rechte:

  ./sudo-start.sh --global --port 443 --proxy-port 8443 \
    --proxy-public-host office.meinnetz.de --open-firewall

  sudo-start.sh nutzt sudo (sonst su) nur bei Bedarf und öffnet die
  Ports auf Wunsch in ufw/firewalld. Details: ./sudo-start.sh --help.
EOF
}

# Lifecycle dispatch reuses the Python launcher; it never triggers setup.
case "${1:-}" in
  cleanup)
    shift
    exec bash "$ROOT/cleanup.sh" "$@"
    ;;
  mini-services|status|stop|restart)
    START_COMMAND="$1"; shift
    CONTROL_PYTHON="${SIMPLEOFFICE_MINI_SERVICES_PYTHON:-$PYTHON}"
    if [ -z "${SIMPLEOFFICE_MINI_SERVICES_PYTHON:-}" ] && [ -x "$VENV/bin/python" ]; then
      CONTROL_PYTHON="$VENV/bin/python"
    fi
    cd "$ROOT"
    if [ "$START_COMMAND" = mini-services ]; then
      exec "$CONTROL_PYTHON" -m tools.mini_services "$@"
    fi
    exec "$CONTROL_PYTHON" -m tools.launcher "$START_COMMAND" "$@"
    ;;
  start) shift ;;
  setup) START_MODE=setup; shift ;;
  run) START_MODE=run; shift ;;
esac

while [ "$#" -gt 0 ]; do
  case "$1" in
    --google-json)
      [ "$#" -ge 2 ] || { echo "--google-json benötigt einen Dateipfad." >&2; exit 2; }
      export SIMPLEOFFICE_GOOGLE_CREDENTIALS_FILE="$2"; shift 2 ;;
    --public-url)
      [ "$#" -ge 2 ] || { echo "--public-url benötigt eine URL." >&2; exit 2; }
      case "$2" in
        https://*) ;;
        *) echo "--public-url muss mit https:// beginnen." >&2; exit 2 ;;
      esac
      export SIMPLEOFFICE_GOOGLE_REDIRECT_URI="${2%/}/auth/google/callback"; shift 2 ;;
    --google-redirect-uri)
      [ "$#" -ge 2 ] || { echo "--google-redirect-uri benötigt eine URL." >&2; exit 2; }
      export SIMPLEOFFICE_GOOGLE_REDIRECT_URI="$2"; shift 2 ;;
    --secret-key-file)
      [ "$#" -ge 2 ] || { echo "--secret-key-file benötigt einen Dateipfad." >&2; exit 2; }
      [ -r "$2" ] || { echo "Session-Schlüsseldatei ist nicht lesbar: $2" >&2; exit 2; }
      IFS= read -r SIMPLEOFFICE_SECRET_KEY < "$2" || true
      [ -n "$SIMPLEOFFICE_SECRET_KEY" ] || { echo "Session-Schlüsseldatei ist leer: $2" >&2; exit 2; }
      export SIMPLEOFFICE_SECRET_KEY; shift 2 ;;
    --trusted-proxy-hops)
      [ "$#" -ge 2 ] || { echo "--trusted-proxy-hops benötigt eine Anzahl." >&2; exit 2; }
      case "$2" in *[!0-9]*|'') echo "Proxy-Anzahl muss eine ganze Zahl sein." >&2; exit 2 ;; esac
      [ "$2" -le 16 ] || { echo "Proxy-Anzahl muss zwischen 0 und 16 liegen." >&2; exit 2; }
      export SIMPLEOFFICE_TRUSTED_PROXY_HOPS="$2"; shift 2 ;;
    --host)
      [ "$#" -ge 2 ] || { echo "--host benötigt eine Adresse." >&2; exit 2; }
      [ -n "$2" ] || { echo "--host darf nicht leer sein." >&2; exit 2; }
      export SIMPLEOFFICE_HOST="$2"; shift 2 ;;
    --port)
      [ "$#" -ge 2 ] || { echo "--port benötigt eine Zahl." >&2; exit 2; }
      case "$2" in *[!0-9]*|'') echo "Port muss eine ganze Zahl sein." >&2; exit 2 ;; esac
      [ "$2" -ge 1 ] && [ "$2" -le 65535 ] || { echo "Port muss zwischen 1 und 65535 liegen." >&2; exit 2; }
      if [ "$2" -lt 1024 ] && [ "$(id -u)" -ne 0 ]; then
        echo "Hinweis: Ports unter 1024 brauchen Root-Rechte – siehe ./sudo-start.sh --help." >&2
      fi
      export SIMPLEOFFICE_PORT="$2"; shift 2 ;;
    --global)
      export SIMPLEOFFICE_HOST="0.0.0.0"
      export SIMPLEOFFICE_LAN_PROXY_GLOBAL="1"
      export SIMPLEOFFICE_LAN_PROXY_BIND_HOST="0.0.0.0"
      echo "Hinweis: globaler Start – Server und LAN-Proxy lauschen auf allen Interfaces. Firewall-Zugriff auf vertrauenswürdige Netze beschränken!" >&2
      shift ;;
    --proxy-bind)
      [ "$#" -ge 2 ] || { echo "--proxy-bind benötigt eine Adresse." >&2; exit 2; }
      [ -n "$2" ] || { echo "--proxy-bind darf nicht leer sein." >&2; exit 2; }
      export SIMPLEOFFICE_LAN_PROXY_BIND_HOST="$2"; shift 2 ;;
    --proxy-port)
      [ "$#" -ge 2 ] || { echo "--proxy-port benötigt eine Zahl." >&2; exit 2; }
      case "$2" in *[!0-9]*|'') echo "Proxy-Port muss eine ganze Zahl sein." >&2; exit 2 ;; esac
      [ "$2" -ge 1024 ] && [ "$2" -le 65535 ] || { echo "Proxy-Port muss zwischen 1024 und 65535 liegen." >&2; exit 2; }
      export SIMPLEOFFICE_LAN_PROXY_PORT="$2"; shift 2 ;;
    --proxy-public-host)
      [ "$#" -ge 2 ] || { echo "--proxy-public-host benötigt einen Hostnamen." >&2; exit 2; }
      [ -n "$2" ] || { echo "--proxy-public-host darf nicht leer sein." >&2; exit 2; }
      export SIMPLEOFFICE_LAN_PROXY_PUBLIC_HOST="$2"; shift 2 ;;
    --proxy-public-port)
      [ "$#" -ge 2 ] || { echo "--proxy-public-port benötigt eine Zahl." >&2; exit 2; }
      case "$2" in *[!0-9]*|'') echo "Proxy-Anzeigeport muss eine ganze Zahl sein." >&2; exit 2 ;; esac
      [ "$2" -ge 1 ] && [ "$2" -le 65535 ] || { echo "Proxy-Anzeigeport muss zwischen 1 und 65535 liegen." >&2; exit 2; }
      export SIMPLEOFFICE_LAN_PROXY_PUBLIC_PORT="$2"; shift 2 ;;
    --threads)
      [ "$#" -ge 2 ] || { echo "--threads benötigt eine Anzahl." >&2; exit 2; }
      case "$2" in *[!0-9]*|'') echo "Thread-Anzahl muss eine ganze Zahl sein." >&2; exit 2 ;; esac
      [ "$2" -ge 1 ] && [ "$2" -le 64 ] || { echo "Thread-Anzahl muss zwischen 1 und 64 liegen." >&2; exit 2; }
      export SIMPLEOFFICE_WSGI_THREADS="$2"; shift 2 ;;
    --channel-timeout)
      [ "$#" -ge 2 ] || { echo "--channel-timeout benötigt Sekunden." >&2; exit 2; }
      case "$2" in *[!0-9]*|'') echo "Timeout muss eine ganze Zahl sein." >&2; exit 2 ;; esac
      [ "$2" -ge 10 ] && [ "$2" -le 3600 ] || { echo "Timeout muss zwischen 10 und 3600 Sekunden liegen." >&2; exit 2; }
      export SIMPLEOFFICE_WSGI_CHANNEL_TIMEOUT="$2"; shift 2 ;;
    --reindex-osm)
      export SIMPLEOFFICE_OSM_REINDEX_ON_START=1; shift ;;
    --check-system)
      CHECK_SYSTEM=1; shift ;;
    --standalone)
      STANDALONE=1; shift ;;
    --venv)
      [ "$#" -ge 2 ] && [ -n "$2" ] || { echo "--venv benötigt einen Pfad." >&2; exit 2; }
      VENV="$2"; VENV_EXPLICIT=1; shift 2 ;;
    --help|-h)
      usage; exit 0 ;;
    *)
      echo "Unbekannte Option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

# Relative paths are interpreted relative to the project, not to the caller.
case "$VENV" in
  /*) ;;
  *) VENV="$ROOT/$VENV" ;;
esac
if [ "$VENV_EXPLICIT" -eq 1 ]; then
  export SIMPLEOFFICE_NATIVE_PACKAGES=0
fi

# macOS and Windows (Git Bash / MSYS2 / Cygwin) use a portable stdlib launcher.
# Native Windows cmd/PowerShell cannot execute a .sh file without Bash.
OS_NAME="$(uname -s 2>/dev/null || printf unknown)"
case "$OS_NAME" in
  Darwin|MINGW*|MSYS*|CYGWIN*)
    if [ "$STANDALONE" -eq 1 ]; then
      echo "--standalone ist auf $OS_NAME nicht verfügbar." >&2
      exit 2
    fi
    HELPER_PATH="$ROOT/tools/cross_platform_start.py"
    if [ "$OS_NAME" != Darwin ] && command -v cygpath >/dev/null 2>&1; then
      VENV="$(cygpath -w "$VENV")"
      HELPER_PATH="$(cygpath -w "$HELPER_PATH")"
    fi
    HELPER_ARGS=()
    if [ "$CHECK_SYSTEM" -eq 1 ]; then HELPER_ARGS+=(--check-system); fi
    HELPER_PYTHON=""
    for candidate in python3.14 python3.13 python3.12 python3.11 python3 python; do
      if command -v "$candidate" >/dev/null 2>&1; then
        HELPER_PYTHON="$candidate"
        break
      fi
    done
    if [ -n "$HELPER_PYTHON" ]; then
      exec "$HELPER_PYTHON" "$HELPER_PATH" --venv "$VENV" --mode "$START_MODE" "${HELPER_ARGS[@]}" "$@"
    fi
    if command -v py >/dev/null 2>&1; then
      exec py -3 "$HELPER_PATH" --venv "$VENV" --mode "$START_MODE" "${HELPER_ARGS[@]}" "$@"
    fi
    echo "Python wurde nicht gefunden; installiere CPython 3.14." >&2
    exit 1
    ;;
esac

if [ -n "${TERMUX_VERSION:-}" ] \
  || { [ -n "${PREFIX:-}" ] && [ -x "${PREFIX}/bin/pkg" ]; } \
  || [ -x /data/data/com.termux/files/usr/bin/pkg ] \
  || command -v termux-info >/dev/null 2>&1; then
  IS_TERMUX=1
fi

detect_linux_distribution() {
  if [ "$IS_TERMUX" -eq 1 ]; then
    DISTRO_NAME="Termux"
    return 0
  fi
  if [ -r /etc/os-release ]; then
    # /etc/os-release is the standard Linux distribution metadata source.
    # shellcheck disable=SC1091
    DISTRO_NAME="$(. /etc/os-release; printf '%s' "${PRETTY_NAME:-${ID:-Linux}}")"
  else
    DISTRO_NAME="$(uname -s 2>/dev/null || printf 'Linux')"
  fi
}

detect_native_package_manager() {
  if [ "$IS_TERMUX" -eq 1 ] && command -v pkg >/dev/null 2>&1; then
    NATIVE_PM="pkg"
  elif command -v apt-get >/dev/null 2>&1; then
    NATIVE_PM="apt"
  elif command -v dnf >/dev/null 2>&1; then
    NATIVE_PM="dnf"
  elif command -v yum >/dev/null 2>&1; then
    NATIVE_PM="yum"
  elif command -v pacman >/dev/null 2>&1; then
    NATIVE_PM="pacman"
  elif command -v apk >/dev/null 2>&1; then
    NATIVE_PM="apk"
  elif command -v zypper >/dev/null 2>&1; then
    NATIVE_PM="zypper"
  else
    NATIVE_PM=""
  fi
}

run_privileged() {
  if [ "$(id -u)" -eq 0 ]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    if [ -t 0 ]; then
      sudo "$@"
    else
      sudo -n "$@"
    fi
  else
    return 126
  fi
}

native_package_installed() {
  package="$1"
  case "$NATIVE_PM" in
    pkg|apt)
      command -v dpkg-query >/dev/null 2>&1 && dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q '^install ok installed$'
      ;;
    dnf|yum|zypper)
      command -v rpm >/dev/null 2>&1 && rpm -q "$package" >/dev/null 2>&1
      ;;
    pacman)
      pacman -Q "$package" >/dev/null 2>&1
      ;;
    apk)
      apk info -e "$package" >/dev/null 2>&1
      ;;
    *)
      return 1
      ;;
  esac
}

native_package_available() {
  package="$1"
  native_package_installed "$package" && return 0
  case "$NATIVE_PM" in
    pkg)
      pkg show "$package" >/dev/null 2>&1
      ;;
    apt)
      command -v apt-cache >/dev/null 2>&1 && apt-cache show "$package" >/dev/null 2>&1
      ;;
    dnf)
      dnf -q list --available "$package" >/dev/null 2>&1
      ;;
    yum)
      yum -q list available "$package" >/dev/null 2>&1
      ;;
    pacman)
      pacman -Si "$package" >/dev/null 2>&1
      ;;
    apk)
      apk search -e "$package" 2>/dev/null | grep -q .
      ;;
    zypper)
      zypper --non-interactive info "$package" >/dev/null 2>&1
      ;;
    *)
      return 1
      ;;
  esac
}

install_native_packages() {
  [ "$#" -gt 0 ] || return 0
  case "$NATIVE_PM" in
    pkg)
      pkg install -y "$@"
      ;;
    apt)
      run_privileged apt-get install -y --no-install-recommends "$@"
      ;;
    dnf)
      run_privileged dnf install -y "$@"
      ;;
    yum)
      run_privileged yum install -y "$@"
      ;;
    pacman)
      run_privileged pacman -S --needed --noconfirm "$@"
      ;;
    apk)
      run_privileged apk add --no-cache "$@"
      ;;
    zypper)
      run_privileged zypper --non-interactive install -y "$@"
      ;;
    *)
      return 1
      ;;
  esac
}

python_runtime_packages() {
  case "$NATIVE_PM" in
    pkg) printf '%s\n' "python" ;;
    apt) printf '%s\n' "python3 python3-venv" ;;
    dnf|yum) printf '%s\n' "python3" ;;
    pacman) printf '%s\n' "python" ;;
    apk) printf '%s\n' "python3 py3-pip" ;;
    zypper) printf '%s\n' "python3" ;;
    *) printf '%s\n' "" ;;
  esac
}

native_python_packages() {
  case "$NATIVE_PM" in
    pkg)
      printf '%s\n' "python-cryptography python-pillow"
      ;;
    apt)
      printf '%s\n' "python3-venv python3-flask python3-bs4 python3-reportlab python3-pypdf python3-waitress python3-watchdog python3-cryptography python3-pil"
      ;;
    dnf|yum)
      printf '%s\n' "python3-flask python3-reportlab python3-pypdf python3-waitress python3-watchdog python3-cryptography python3-pillow"
      ;;
    pacman)
      printf '%s\n' "python-flask python-reportlab python-pypdf python-waitress python-watchdog python-cryptography python-pillow"
      ;;
    apk)
      printf '%s\n' "py3-flask py3-reportlab py3-pypdf py3-waitress py3-watchdog py3-cryptography py3-pillow"
      ;;
    zypper)
      printf '%s\n' "python3-Flask python3-reportlab python3-pypdf python3-waitress python3-watchdog python3-cryptography python3-Pillow"
      ;;
    *)
      printf '%s\n' ""
      ;;
  esac
}

termux_build_packages() {
  printf '%s\n' "clang make pkg-config libffi openssl argon2"
}

python_is_compatible() {
  command -v "$PYTHON" >/dev/null 2>&1 || return 1
  "$PYTHON" "$ROOT/simpleoffice_runtime_support.py"
}

ensure_python_runtime() {
  if python_is_compatible; then
    return 0
  fi
  if command -v "$PYTHON" >/dev/null 2>&1; then
    current_version="$($PYTHON -c 'import sys; print(".".join(map(str, sys.version_info[:3])))' 2>/dev/null || printf 'unbekannt')"
    echo "Vorhandenes $PYTHON ($current_version) ist nicht freigegeben; benötigt wird CPython 3.11–3.14." >&2
  else
    echo "Python 3 wurde nicht gefunden; prüfe native Pakete für $DISTRO_NAME ..."
  fi

  packages="$(python_runtime_packages)"
  [ -n "$packages" ] || return 1

  available=""
  for package in $packages; do
    if native_package_available "$package"; then
      available="$available $package"
    fi
  done
  [ -n "$available" ] || return 1

  echo "  installiere/aktualisiere Python-Laufzeit über $NATIVE_PM:$available"
  # shellcheck disable=SC2086
  install_native_packages $available || return 1
  python_is_compatible
}

prepare_native_python_packages() {
  [ -n "$NATIVE_PM" ] || return 0
  [ "${SIMPLEOFFICE_NATIVE_PACKAGES:-1}" != "0" ] || {
    echo "Native Python-Pakete wurden über SIMPLEOFFICE_NATIVE_PACKAGES=0 deaktiviert."
    return 0
  }

  echo "$DISTRO_NAME erkannt: prüfe Python-Pakete über $NATIVE_PM vor pip ..."
  candidates="$(native_python_packages)"
  [ -n "$candidates" ] || return 0

  missing=""
  for package in $candidates; do
    if native_package_installed "$package"; then
      echo "  nutze Systempaket: $package"
      NATIVE_PACKAGES_FOUND=1
    elif native_package_available "$package"; then
      missing="$missing $package"
    fi
  done

  if [ -n "$missing" ]; then
    echo "  installiere verfügbare Systempakete:$missing"
    # Ein fehlendes sudo oder ein Repository-Problem darf den sicheren pip-Fallback
    # nicht verhindern. Termux bleibt absichtlich strikt, weil native Wheels dort
    # oft nicht zuverlässig gebaut werden können.
    # shellcheck disable=SC2086
    if install_native_packages $missing; then
      NATIVE_PACKAGES_FOUND=1
    elif [ "$IS_TERMUX" -eq 1 ]; then
      echo "Termux-Systempakete konnten nicht installiert werden." >&2
      exit 1
    else
      echo "  Systempakete konnten nicht vollständig installiert werden; pip ergänzt später nur Fehlendes." >&2
    fi
  fi

  if [ "$NATIVE_PACKAGES_FOUND" -eq 1 ]; then
    USE_SYSTEM_SITE_PACKAGES=1
  fi
}

venv_uses_system_site_packages() {
  [ -f "$VENV/pyvenv.cfg" ] && grep -Eiq '^include-system-site-packages[[:space:]]*=[[:space:]]*true$' "$VENV/pyvenv.cfg"
}

piper_available() {
  command -v piper >/dev/null 2>&1 || [ -x "$VENV/bin/piper" ] ||
    "$VENV/bin/python" -c 'from app.component_runtime import resolve_command; raise SystemExit(not resolve_command("piper"))'
}

optional_engines_ready() {
  [ "$IS_TERMUX" -eq 1 ] && return 0
  if [ "${SIMPLEOFFICE_PIPER_INSTALL:-1}" = "1" ] && ! piper_available; then
    return 1
  fi
  if [ "${SIMPLEOFFICE_OCR_INSTALL:-1}" = "1" ] &&
     ! "$VENV/bin/python" -c 'import rapidocr, onnxruntime' >/dev/null 2>&1; then
    return 1
  fi
  if [ "${SIMPLEOFFICE_SFTP_INSTALL:-1}" = "1" ] &&
     ! "$VENV/bin/python" -c 'import invoke, paramiko' >/dev/null 2>&1; then
    return 1
  fi
  return 0
}

native_dependency_versions_ok() {
  "$VENV/bin/python" - <<'PY'
from importlib.metadata import PackageNotFoundError, version

try:
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version
except ImportError:
    from pip._vendor.packaging.specifiers import SpecifierSet
    from pip._vendor.packaging.version import Version

requirements = {
    "Flask": ">=3.0,<4",
    "argon2-cffi": ">=23.1,<26",
    "defusedxml": ">=0.7,<1",
    "Pillow": ">=13.0.0,<14",
    "reportlab": ">=4.0,<6",
    "pypdf": ">=6.21.4,<8",
    "waitress": ">=3.0,<4",
    "cryptography": ">=50.0.2,<51",
    "watchdog": ">=6,<7",
    "tzdata": ">=2024.1",
}

problems = []
for distribution, specifier in requirements.items():
    try:
        installed = version(distribution)
    except PackageNotFoundError:
        problems.append(f"{distribution}: fehlt ({specifier})")
        continue
    try:
        compatible = Version(installed) in SpecifierSet(specifier)
    except Exception:
        compatible = False
    if not compatible:
        problems.append(f"{distribution}: {installed} passt nicht zu {specifier}")

if problems:
    print("Systempakete decken noch nicht alle Python-Anforderungen ab:")
    for problem in problems:
        print(f"  - {problem}")
    raise SystemExit(1)

print("Native/System-Python-Pakete erfüllen alle SimpleOffice-Web-Anforderungen.")
PY
}

termux_native_dependencies_ok() {
  "$VENV/bin/python" - <<'PY'
import importlib
from importlib.metadata import PackageNotFoundError, version
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    from packaging.specifiers import SpecifierSet
    from packaging.version import Version
except ImportError:
    from pip._vendor.packaging.specifiers import SpecifierSet
    from pip._vendor.packaging.version import Version

requirements = {
    "cryptography": (">=50.0.2,<51", "cryptography"),
    "Pillow": (">=13.0.0,<14", "PIL"),
}
problems = []
for distribution, (specifier, module) in requirements.items():
    try:
        installed = version(distribution)
        if Version(installed) not in SpecifierSet(specifier):
            problems.append(f"{distribution}: {installed} passt nicht zu {specifier}")
            continue
        importlib.import_module(module)
    except PackageNotFoundError:
        problems.append(f"{distribution}: fehlt ({specifier})")
    except Exception as exc:
        problems.append(f"{distribution}/{module}: nicht importierbar: {exc}")

try:
    ZoneInfo("Europe/Berlin")
except ZoneInfoNotFoundError:
    problems.append("tzdata: Zeitzone Europe/Berlin fehlt")

if problems:
    print("Termux-native Web-Abhängigkeiten sind nicht verwendbar:")
    for problem in problems:
        print(f"  - {problem}")
    raise SystemExit(1)

print("Termux-native Web-Pakete und Zeitzonendaten sind vorhanden und verwendbar.")
PY
}

setup_standalone_runtime() {
  if [ "$IS_TERMUX" -eq 1 ]; then
    echo "--standalone wird unter Termux nicht unterstützt." >&2
    return 2
  fi
  if [ "$CHECK_SYSTEM" -eq 1 ]; then
    echo "--standalone und --check-system lassen sich nicht kombinieren." >&2
    return 2
  fi

  local uv_cmd managed_python
  local tools_dir="$ROOT/.runtime-tools"
  VENV="$ROOT/.venv-standalone"
  mkdir -p "$tools_dir"
  if command -v uv >/dev/null 2>&1; then
    uv_cmd="$(command -v uv)"
  else
    uv_cmd="$tools_dir/uv-bootstrap/bin/uv"
    if [ ! -x "$uv_cmd" ]; then
      echo "Standalone: installiere uv über pip in die projektlokale Werkzeugumgebung ..."
      "$BOOTSTRAP_PYTHON" -m venv "$tools_dir/uv-bootstrap" || {
        echo "Python-venv fehlt. Ubuntu: sudo apt install python3-venv" >&2
        return 1
      }
      "$tools_dir/uv-bootstrap/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: 'uv>=0.9,<1' || return 1
    fi
  fi
  echo "Standalone: prüfe verwaltete CPython-3.14-Laufzeit ..."
  UV_PYTHON_INSTALL_DIR="$tools_dir/python" "$uv_cmd" python install 3.14 || return 1
  managed_python="$(UV_PYTHON_INSTALL_DIR="$tools_dir/python" "$uv_cmd" python find --managed-python 3.14)" || return 1
  [ -x "$managed_python" ] || { echo "Kein ausführbares verwaltetes Python gefunden." >&2; return 1; }

  if [ -x "$VENV/bin/python" ] && "$VENV/bin/python" "$ROOT/simpleoffice_runtime_support.py" >/dev/null 2>&1; then
    echo "Standalone: vorhandene Laufzeit $VENV wird wiederverwendet."
  else
    # Keep the default .venv untouched; never silently delete a broken environment.
    if [ -e "$VENV" ]; then
      echo "Standalone-Umgebung $VENV ist nicht verwendbar; keine automatische Löschung." >&2
      return 1
    fi
    UV_PYTHON_INSTALL_DIR="$tools_dir/python" "$uv_cmd" venv --python "$managed_python" --seed "$VENV" || return 1
  fi
  PYTHON="$VENV/bin/python"
  BOOTSTRAP_PYTHON="$PYTHON"
  SIMPLEOFFICE_NATIVE_PACKAGES=0
  export SIMPLEOFFICE_NATIVE_PACKAGES
}

detect_linux_distribution
detect_native_package_manager
# In auto/run mode, a prepared environment is started without installation.
# 'run' intentionally fails if dependencies or the runtime are not usable.
if [ "$STANDALONE" -eq 0 ] && [ "$CHECK_SYSTEM" -eq 0 ] && [ "$START_MODE" != setup ]; then
  if [ -x "$VENV/bin/python" ] &&
     "$VENV/bin/python" "$ROOT/simpleoffice_runtime_support.py" >/dev/null 2>&1 &&
     "$VENV/bin/python" -c 'from importlib.metadata import version; version("simpleoffice4me")' >/dev/null 2>&1 &&
     "$VENV/bin/python" -m pip check >/dev/null 2>&1 &&
     { [ "$START_MODE" = run ] || optional_engines_ready; }; then
    export PATH="$PATH:$VENV/bin"
    cd "$ROOT"
    exec "$VENV/bin/python" -m tools.launcher start
  fi
  if [ "$START_MODE" = run ]; then
    echo "venv nicht startbereit: $VENV. Bitte zuerst setup ausführen." >&2
    exit 1
  fi
fi
if [ "$STANDALONE" -eq 1 ]; then
  setup_standalone_runtime
fi
export PATH="$PATH:$VENV/bin"

RUNTIME_PYTHON="$PYTHON"
if [ -x "$VENV/bin/python" ]; then
  if [ "$CHECK_SYSTEM" -eq 0 ]; then
    PYTHON="$VENV/bin/python"
  fi
  "$VENV/bin/python" "$ROOT/simpleoffice_runtime_support.py"
  RUNTIME_PYTHON="$VENV/bin/python"
elif [ "$CHECK_SYSTEM" -eq 1 ]; then
  if ! python_is_compatible; then
    echo "--check-system verändert das System nicht. Für die Prüfung wird CPython 3.11–3.14 benötigt." >&2
    exit 1
  fi
elif ! ensure_python_runtime; then
  echo "Keine geeignete Python-Laufzeit gefunden. Benötigt wird CPython 3.11–3.14." >&2
  if [ -n "$NATIVE_PM" ]; then
    echo "Erkannter Paketmanager: $NATIVE_PM ($DISTRO_NAME)." >&2
  fi
  exit 1
fi

if [ "$CHECK_SYSTEM" -eq 1 ]; then
  exec "$RUNTIME_PYTHON" "$ROOT/tools/system_requirements.py"
fi

"$RUNTIME_PYTHON" "$ROOT/tools/system_requirements.py" --missing-only
prepare_native_python_packages

if [ "$USE_SYSTEM_SITE_PACKAGES" -eq 1 ] && [ -x "$VENV/bin/python" ] && ! venv_uses_system_site_packages; then
  if python_is_compatible >/dev/null 2>&1; then
    echo "Vorhandene .venv isoliert native Systempakete; erstelle sie kompatibel neu."
    PYTHON="$BOOTSTRAP_PYTHON"
    if ! python_is_compatible >/dev/null 2>&1; then
      echo "Kein freigegebener Bootstrap-Interpreter für den sicheren venv-Neuaufbau verfügbar." >&2
      exit 1
    fi
    echo "Vorhandene venv wird nicht automatisch gelöscht; fehlende Pakete kommen aus pip."
    USE_SYSTEM_SITE_PACKAGES=0
  else
    echo "Freigegebene .venv bleibt erhalten; pip ergänzt fehlende Pakete in dieser Umgebung."
    USE_SYSTEM_SITE_PACKAGES=0
  fi
fi

if [ ! -x "$VENV/bin/python" ]; then
  if [ "$USE_SYSTEM_SITE_PACKAGES" -eq 1 ]; then
    "$PYTHON" -m venv --system-site-packages "$VENV"
  else
    "$PYTHON" -m venv "$VENV"
  fi
fi


if [ "$IS_TERMUX" -eq 1 ]; then
  if ! termux_native_dependencies_ok; then
    echo "Termux-Webpakete und Zeitzonendaten werden erneut installiert/aktualisiert, bevor pip verwendet wird."
    install_native_packages python-cryptography python-pillow
    "$VENV/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: 'tzdata>=2024.1'
    termux_native_dependencies_ok || {
      echo "Die benötigten nativen Termux-Webpakete oder Zeitzonendaten sind weiterhin nicht verwendbar; cryptography wird absichtlich nicht aus Source gebaut." >&2
      exit 1
    }
  fi

  # Android/Termux kann manylinux/musllinux Wheels nicht als native Android-Wheels
  # verwenden. cryptography kommt deshalb ausschließlich aus pkg und bleibt über
  # --system-site-packages sichtbar. SFTP-Kryptografie ist nicht Teil des Webstarts.
  export PIP_ONLY_BINARY="cryptography"
  export PIP_PREFER_BINARY=1

  termux_runtime_requirements=(
    'Flask>=3.0,<4'
    'argon2-cffi>=23.1,<26'
    'defusedxml>=0.7,<1'
    'reportlab>=4.0,<6'
    'pypdf>=6.21.4,<8'
    'waitress>=3.0,<4'
    'watchdog>=6,<7'
    'tzdata>=2024.1'
  )

  echo "Termux: versuche zuerst ausschließlich fertige Wheels für Web-Laufzeitpakete ..."
  if ! "$VENV/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: "${termux_runtime_requirements[@]}"; then
    echo "Nicht alle Web-Laufzeitpakete besitzen ein kompatibles Android-Wheel; installiere Build-Werkzeuge für den kontrollierten Fallback."
    build_packages="$(termux_build_packages)"
    # shellcheck disable=SC2086
    install_native_packages $build_packages
    "$VENV/bin/python" -m pip install --disable-pip-version-check --prefer-binary "${termux_runtime_requirements[@]}"
  fi

  "$VENV/bin/python" -m pip install --disable-pip-version-check --no-deps --editable "$ROOT"
  "$VENV/bin/python" -m pip check
  "$VENV/bin/python" -c 'from argon2 import PasswordHasher; PasswordHasher(); print("argon2-cffi ist vorhanden und verwendbar.")'
elif [ "$USE_SYSTEM_SITE_PACKAGES" -eq 1 ] && native_dependency_versions_ok; then
  echo "Alle benötigten Python-Abhängigkeiten kommen passend aus der Linux-Umgebung; pip installiert nur SimpleOffice selbst."
  "$VENV/bin/python" -m pip install --disable-pip-version-check --no-deps --editable "$ROOT"
else
  echo "pip ergänzt nur fehlende oder nicht passende Web-Abhängigkeiten in der lokalen .venv."
  "$VENV/bin/python" -m pip install --disable-pip-version-check --editable "$ROOT"
fi

install_optional_piper() {
  [ "$IS_TERMUX" -eq 0 ] || {
    echo "Piper-CLI wird unter Termux übersprungen (keine unterstützte Wheel-Installation)."
    return 0
  }
  [ "${SIMPLEOFFICE_PIPER_INSTALL:-1}" = "1" ] || {
    echo "Optionale Piper-Installation ist deaktiviert (SIMPLEOFFICE_PIPER_INSTALL=1 aktiviert sie)."
    return 0
  }
  if piper_available; then
    echo "Piper-CLI ist bereits verfügbar."
    return 0
  fi

  echo "Installiere optionale lokale Piper-CLI ($PIPER_TTS_VERSION) als fertiges Wheel in $VENV ..."
  if ! "$VENV/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: \
      "piper-tts==$PIPER_TTS_VERSION"; then
    echo "WARNUNG: Piper konnte nicht installiert werden; Reader/Mail-Vorlesen bleibt deaktiviert." >&2
    return 0
  fi
  if [ ! -x "$VENV/bin/piper" ]; then
    echo "WARNUNG: Piper-Paket wurde installiert, aber die CLI fehlt in der Projekt-.venv." >&2
    return 0
  fi
  echo "Piper-CLI ist bereit. Stimmdateien werden separat konfiguriert."
}

install_optional_ocr() {
  [ "$IS_TERMUX" -eq 0 ] || {
    echo "RapidOCR/ONNX Runtime werden unter Termux übersprungen; dort bleibt Tesseract verfügbar."
    return 0
  }
  [ "${SIMPLEOFFICE_OCR_INSTALL:-1}" = "1" ] || {
    echo "Optionale RapidOCR-Installation ist deaktiviert (SIMPLEOFFICE_OCR_INSTALL=1 aktiviert sie)."
    return 0
  }
  if "$VENV/bin/python" -c 'import rapidocr, onnxruntime' >/dev/null 2>&1; then
    echo "RapidOCR und ONNX Runtime sind bereits in $VENV verfügbar."
    return 0
  fi

  echo "Installiere optionale RapidOCR/ONNX Runtime Wheels in $VENV ..."
  if ! "$VENV/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: \
      "rapidocr==$RAPIDOCR_VERSION" "onnxruntime==$ONNXRUNTIME_VERSION"; then
    echo "WARNUNG: RapidOCR/ONNX Runtime konnten nicht installiert werden; Tesseract-OCR bleibt verfügbar." >&2
    return 0
  fi
  if ! "$VENV/bin/python" -c 'import rapidocr, onnxruntime' >/dev/null 2>&1; then
    echo "WARNUNG: RapidOCR/ONNX Runtime wurden installiert, lassen sich aber nicht importieren." >&2
    return 0
  fi
  echo "RapidOCR und ONNX Runtime sind bereit. Modelle werden bei der Installation nicht geladen."
}

install_optional_sftp() {
  [ "$IS_TERMUX" -eq 0 ] || {
    echo "Paramiko wird unter Termux separat durch ./start-sftp.sh mit nativen pkg-Paketen eingerichtet."
    return 0
  }
  [ "${SIMPLEOFFICE_SFTP_INSTALL:-1}" = "1" ] || {
    echo "Optionale Paramiko-Installation ist deaktiviert (SIMPLEOFFICE_SFTP_INSTALL=1 aktiviert sie)."
    return 0
  }
  if "$VENV/bin/python" -c 'import invoke, paramiko' >/dev/null 2>&1; then
    echo "Paramiko und Invoke sind in $VENV verfügbar."
    return 0
  fi

  echo "Installiere optionale Paramiko/Invoke-Wheels in $VENV ..."
  if ! "$VENV/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: \
      'paramiko>=3.5,<6' 'invoke>=2.0'; then
    echo "WARNUNG: Paramiko/Invoke konnten nicht installiert werden; SFTP bleibt deaktiviert." >&2
    return 0
  fi
  if ! "$VENV/bin/python" -c 'import invoke, paramiko' >/dev/null 2>&1; then
    echo "WARNUNG: Paramiko/Invoke wurden installiert, lassen sich aber nicht importieren." >&2
    return 0
  fi
  echo "Paramiko und Invoke sind bereit."
}

install_optional_sftp
install_optional_ocr
install_optional_piper

# Both regular and standalone Linux starts use isolated Python environments.
# Install optional browser export requirements into the *running* interpreter.
# Do not attempt Linux Playwright wheels on Termux / Android.
if [ "$IS_TERMUX" -eq 0 ] && [ "${SIMPLEOFFICE_WEB_EXPORT_INSTALL:-1}" != "0" ]; then
  echo "Webseitenexport: prüfe Playwright/Chromium in $VENV ..."
  if ! "$VENV/bin/python" -c 'import playwright.sync_api' >/dev/null 2>&1; then
    if ! "$VENV/bin/python" -m pip install --disable-pip-version-check --only-binary=:all: 'playwright==1.65.2'; then
      echo "WARNUNG: Playwright konnte nicht installiert werden; PDF/PNG-Webexport bleibt deaktiviert." >&2
    fi
  fi
  if "$VENV/bin/python" -c 'import playwright.sync_api' >/dev/null 2>&1; then
    if ! "$VENV/bin/python" -c 'from pathlib import Path; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); executable=p.chromium.executable_path; p.stop(); assert Path(executable).is_file()' >/dev/null 2>&1; then
      if ! "$VENV/bin/python" -m playwright install chromium; then
        echo "WARNUNG: Chromium konnte nicht installiert werden; PDF/PNG-Webexport bleibt deaktiviert." >&2
      fi
    fi
  fi
fi

"$VENV/bin/python" "$ROOT/tools/install_invoice_validator.py" || true
"$VENV/bin/python" "$ROOT/tools/install_xrechnung_validator.py" || true
if [ "$START_MODE" = setup ]; then
  echo "venv-Einrichtung abgeschlossen: $VENV"
  exit 0
fi
cd "$ROOT"
exec "$VENV/bin/python" -m tools.launcher start "$@"

#!/usr/bin/env bash
# WebSDR Bootstrap: neueste Release laden, entpacken, Installer starten.
#
# Verwendung (auf dem Pi / Debian):
#   wget -O install-websdr.sh https://github.com/DK8DE/websdr/releases/latest/download/install-websdr.sh
#   chmod +x install-websdr.sh
#   sudo ./install-websdr.sh
#
# Optional feste Version:  sudo ./install-websdr.sh 1.2.10
set -euo pipefail

REPO="DK8DE/websdr"
API_URL="https://api.github.com/repos/${REPO}/releases/latest"

die() {
  echo "Fehler: $*" >&2
  exit 1
}

need_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Befehl fehlt: $1"
}

need_cmd curl
need_cmd tar
need_cmd grep
need_cmd sed

VER="${1:-}"
VER="${VER#v}"
if [[ -z "$VER" ]]; then
  echo "Neueste Versionsnummer von GitHub holen …"
  json="$(curl -fsSL "$API_URL")" || die "GitHub API nicht erreichbar"
  VER="$(printf '%s\n' "$json" | grep -o '"tag_name": *"v[^"]*"' | head -1 | sed 's/.*"v//;s/"//')"
  VER="${VER#v}"
fi
[[ -n "$VER" ]] || die "Versionsnummer konnte nicht ermittelt werden"

TGZ="websdr-${VER}.tar.gz"
URL="https://github.com/${REPO}/releases/download/v${VER}/${TGZ}"

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/websdr-install.XXXXXX")"
cleanup() {
  rm -rf "$WORKDIR"
}
trap cleanup EXIT

echo "Installiere WebSDR ${VER} …"
echo "Download: ${URL}"
cd "$WORKDIR"
curl -fL --retry 3 -o "$TGZ" "$URL" || die "Download fehlgeschlagen: ${URL}"

echo "Entpacken …"
tar xzf "$TGZ"
[[ -d "websdr-${VER}" ]] || die "Archiv enthält kein Verzeichnis websdr-${VER}"
cd "websdr-${VER}"
chmod +x install/install.sh

echo "Installer starten …"
if [[ "$(id -u)" -eq 0 ]]; then
  ./install/install.sh
else
  need_cmd sudo
  sudo ./install/install.sh
fi

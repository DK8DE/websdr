#!/bin/bash
# Hostname für die Web-UI (nur per sudoers freigeben).
set -euo pipefail

name="${1:-}"
if [[ -z "$name" ]]; then
  echo "Hostname fehlt" >&2
  exit 1
fi
# RFC 1123 Label: 1–63 Zeichen, Buchstaben/Ziffern/Bindestrich, nicht am Rand
if [[ ! "$name" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ ]]; then
  echo "Ungültiger Hostname: $name" >&2
  exit 1
fi
# Keine Grossbuchstaben im Dateisystem-Hostname (üblich unter Linux)
name="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')"

hostnamectl set-hostname "$name"

# 127.0.1.1-Eintrag anpassen (vermeidet „unable to resolve host“)
if [[ -f /etc/hosts ]]; then
  if grep -qE '^[[:space:]]*127\.0\.1\.1[[:space:]]' /etc/hosts; then
    sed -i -E "s/^[[:space:]]*127\.0\.1\.1[[:space:]].*/127.0.1.1\t${name}/" /etc/hosts
  else
    printf '127.0.1.1\t%s\n' "$name" >> /etc/hosts
  fi
fi

echo "Hostname: $name"

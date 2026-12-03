#!/bin/bash
# Drop-in für Transkript-Worker (Nice/CPU) – per sudoers, keine Interaktion.
set -euo pipefail
NICE="${1:-15}"
THREADS="${2:-2}"
if ! [[ "$NICE" =~ ^[0-9]+$ ]] || (( NICE > 19 )); then
  echo "Nice muss 0–19 sein" >&2
  exit 1
fi
if ! [[ "$THREADS" =~ ^[0-9]+$ ]] || (( THREADS < 1 )) || (( THREADS > 8 )); then
  echo "Threads muss 1–8 sein" >&2
  exit 1
fi
# CPUQuota in % einer CPU: 1 Thread ≈ 100 %, Deckel bei Threads
QUOTA=$((THREADS * 100))
USER_NAME="${SUDO_USER:-${USER:-dk8de}}"
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"
if [[ -d "$HOME_DIR/websdr" ]]; then
  PREFIX=websdr
elif [[ -d "$HOME_DIR/aufzeichnen" ]]; then
  PREFIX=aufzeichnen
else
  PREFIX=websdr
fi
UNIT="${PREFIX}-transcript.service"
DROP="/etc/systemd/system/${UNIT}.d"
mkdir -p "$DROP"
cat > "$DROP/nice.conf" <<EOF
[Service]
Nice=${NICE}
CPUWeight=20
CPUQuota=${QUOTA}%
EOF
systemctl daemon-reload
# Neustart nur wenn Unit aktiv/enabled – Aufrufer steuert ggf. selbst
if systemctl is-enabled --quiet "$UNIT" 2>/dev/null || systemctl is-active --quiet "$UNIT" 2>/dev/null; then
  systemctl restart "$UNIT" || true
fi
echo "OK Nice=${NICE} Threads=${THREADS} CPUQuota=${QUOTA}% → ${UNIT}"

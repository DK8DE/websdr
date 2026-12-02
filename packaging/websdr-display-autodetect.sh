#!/usr/bin/env bash
# Einmalig nach Installation/Neustart: Display per I2C prüfen.
# Antwortet der Touch-Controller → touchdisplay.enabled + websdr-display Autostart.
# Sonst bleibt der Dienst aus. Ergebnis in /var/lib/websdr/display-autodetect.done
set -euo pipefail

APP_HOME="${WEBSDR_HOME:-/home/dk8de/websdr}"
# aus Unit Environment oder Default
if [[ -n "${AUFZEICHNEN_HOME:-}" ]]; then
  APP_HOME="$AUFZEICHNEN_HOME"
fi
STAMP_DIR="/var/lib/websdr"
STAMP="${STAMP_DIR}/display-autodetect.done"
PREFIX="${WEBSDR_SERVICE_PREFIX:-websdr}"
DISPLAY_UNIT="${PREFIX}-display.service"
AUTO_UNIT="${PREFIX}-display-autodetect.service"
USER_NAME="$(stat -c '%U' "$APP_HOME" 2>/dev/null || echo dk8de)"
VENV_PY="${APP_HOME}/venv/bin/python"
PROBE="${APP_HOME}/bin/touchdisplay/probe_display.py"
CFG="${APP_HOME}/config.json"

log() { echo "[display-autodetect] $*"; }

mkdir -p "$STAMP_DIR"

if [[ -f "$STAMP" ]]; then
  log "bereits erledigt ($(cat "$STAMP" 2>/dev/null || true)) – Abbruch"
  exit 0
fi

# Config schon manuell aktiviert → nichts überschreiben, nur stempel
if [[ -f "$CFG" ]] && "$VENV_PY" - "$CFG" <<'PY' 2>/dev/null
import json, sys
c = json.load(open(sys.argv[1], encoding="utf-8"))
sys.exit(0 if (c.get("touchdisplay") or {}).get("enabled") or (c.get("local_audio") or {}).get("enabled") else 1)
PY
then
  log "Display/Audio bereits in Config aktiv – kein Autodetect nötig"
  echo "skipped_already_enabled $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$STAMP"
  systemctl disable "$AUTO_UNIT" 2>/dev/null || true
  exit 0
fi

# SPI/I2C nach Reboot kurz abwarten
for _ in $(seq 1 30); do
  if [[ -e /dev/i2c-1 && -e /dev/spidev0.0 ]]; then
    break
  fi
  sleep 1
done

if [[ ! -x "$VENV_PY" || ! -f "$PROBE" ]]; then
  log "Probe/venv fehlt – Display bleibt aus"
  echo "missing_probe $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$STAMP"
  systemctl disable "$AUTO_UNIT" 2>/dev/null || true
  exit 0
fi

set +e
OUT="$("$VENV_PY" "$PROBE" 2>&1)"
RC=$?
set -e
log "$OUT"

if [[ "$RC" -ne 0 ]]; then
  log "kein Display erkannt – Dienst bleibt aus"
  echo "absent $(date -u +%Y-%m-%dT%H:%M:%SZ) $OUT" > "$STAMP"
  systemctl disable --now "$DISPLAY_UNIT" 2>/dev/null || true
  systemctl disable "$AUTO_UNIT" 2>/dev/null || true
  exit 0
fi

log "Display erkannt – aktiviere touchdisplay + $DISPLAY_UNIT"
sudo -u "$USER_NAME" "$VENV_PY" - "$CFG" <<'PY'
import json, sys
from pathlib import Path
path = Path(sys.argv[1])
raw = {}
if path.is_file():
    raw = json.loads(path.read_text(encoding="utf-8"))
td = dict(raw.get("touchdisplay") or {})
td["enabled"] = True
raw["touchdisplay"] = td
tmp = path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
tmp.replace(path)
print("touchdisplay.enabled=true")
PY

systemctl enable "$DISPLAY_UNIT" 2>/dev/null || true
systemctl restart "$DISPLAY_UNIT" || systemctl start "$DISPLAY_UNIT" || true
echo "present $(date -u +%Y-%m-%dT%H:%M:%SZ) $OUT" > "$STAMP"
systemctl disable "$AUTO_UNIT" 2>/dev/null || true
log "fertig"
exit 0

#!/bin/bash
# Wird nur per sudoers von websdr_update.py aufgerufen.
# Erwartet Staging unter /var/tmp/websdr-update-staging (von websdr_update vorbereitet).
set -euo pipefail

STAGING="/var/tmp/websdr-update-staging"
if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  USER_NAME="$SUDO_USER"
else
  USER_NAME="$(logname 2>/dev/null || echo pi)"
fi
HOME_DIR="$(getent passwd "$USER_NAME" | cut -d: -f6)"

# Ziel-Home: Marker aus Staging, sonst websdr vor aufzeichnen
if [[ -f "$STAGING/target_home" ]]; then
  APP_HOME="$(tr -d '[:space:]' < "$STAGING/target_home")"
elif [[ -d "$HOME_DIR/websdr" ]]; then
  APP_HOME="$HOME_DIR/websdr"
elif [[ -d "$HOME_DIR/aufzeichnen" ]]; then
  APP_HOME="$HOME_DIR/aufzeichnen"
else
  APP_HOME="$HOME_DIR/websdr"
fi

if [[ -f "$STAGING/service_prefix" ]]; then
  PREFIX="$(tr -d '[:space:]' < "$STAGING/service_prefix")"
elif [[ "$(basename "$APP_HOME")" == "aufzeichnen" ]]; then
  PREFIX="aufzeichnen"
else
  PREFIX="websdr"
fi

if [[ ! -d "$STAGING/bin" || ! -d "$STAGING/site" ]]; then
  echo "Staging unvollständig: $STAGING"
  exit 1
fi

if [[ ! -d "$APP_HOME" ]]; then
  echo "Ziel-Home fehlt: $APP_HOME"
  exit 1
fi

# Vor dem Update: Katalog-Snapshot (falls schon eine SQLite-Datenbank existiert) bzw.
# Kopie des alten upload_state.json – die Migration auf SQLite ist damit jederzeit umkehrbar.
if [[ -f "$APP_HOME/db/websdr.db" && -f "$STAGING/bin/db_tools.py" && -x "$APP_HOME/venv/bin/python" ]]; then
  sudo -u "$USER_NAME" "$APP_HOME/venv/bin/python" "$STAGING/bin/db_tools.py" backup --tag preupdate \
    >/dev/null 2>&1 || echo "WARNUNG: DB-Snapshot vor dem Update fehlgeschlagen" >&2
fi
if [[ -f "$APP_HOME/upload_state.json" && ! -f "$APP_HOME/upload_state.json.pre-sqlite" ]]; then
  cp -a "$APP_HOME/upload_state.json" "$APP_HOME/upload_state.json.pre-sqlite" || true
fi
mkdir -p "$APP_HOME/db" "$APP_HOME/db_backups"

systemctl stop "${PREFIX}-multi-rx.service" "${PREFIX}-upload.service" || true
systemctl stop "${PREFIX}-display.service" 2>/dev/null || true
# Web kurz laufen lassen bis Replace fertig – dann restart

rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$STAGING/bin/" "$APP_HOME/bin/"
rsync -a --delete "$STAGING/site/" "$APP_HOME/site/"
if [[ -f "$STAGING/VERSION" ]]; then
  install -m 644 "$STAGING/VERSION" "$APP_HOME/VERSION"
fi
if [[ -f "$STAGING/requirements.txt" ]]; then
  install -m 644 "$STAGING/requirements.txt" "$APP_HOME/requirements.txt"
  if [[ -x "$APP_HOME/venv/bin/pip" ]]; then
    if ! sudo -u "$USER_NAME" "$APP_HOME/venv/bin/pip" install -r "$APP_HOME/requirements.txt"; then
      echo "WARNUNG: pip install -r requirements.txt fehlgeschlagen" >&2
    fi
    # Pflicht-Module für Empfang (scipy u. a.) – sonst startet multi_rx mit ImportError
    if ! sudo -u "$USER_NAME" "$APP_HOME/venv/bin/python" -c \
      "import flask, numpy, scipy, waitress"; then
      echo "WARNUNG: Pflicht-Module unvollständig – versuche scipy nachzuziehen" >&2
      sudo -u "$USER_NAME" "$APP_HOME/venv/bin/pip" install 'scipy>=1.7' 'numpy>=1.21' || true
    fi
  fi
fi

# SQLite-CLI (nur zur manuellen Diagnose) + Mindestversion der Python-Bibliothek prüfen
if command -v apt-get >/dev/null; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y sqlite3 2>/dev/null || true
fi
if [[ -x "$APP_HOME/venv/bin/python" ]]; then
  if ! "$APP_HOME/venv/bin/python" -c \
    "import sqlite3,sys; sys.exit(0 if sqlite3.sqlite_version_info >= (3, 27) else 1)"; then
    echo "WARNUNG: SQLite < 3.27 – Katalog-Datenbank/Backup eingeschränkt" >&2
  fi
fi

# OS-Packaging nachziehen (idempotent)
if [[ -d "$STAGING/packaging" ]]; then
  [[ -f "$STAGING/packaging/blacklist-rtl-dvb.conf" ]] && \
    install -m 644 "$STAGING/packaging/blacklist-rtl-dvb.conf" /etc/modprobe.d/blacklist-rtl-dvb.conf
  [[ -f "$STAGING/packaging/99-websdr-rtl-sdr.rules" ]] && \
    install -m 644 "$STAGING/packaging/99-websdr-rtl-sdr.rules" /etc/udev/rules.d/99-websdr-rtl-sdr.rules
  [[ -f "$STAGING/packaging/53-hackrf.rules" ]] && \
    install -m 644 "$STAGING/packaging/53-hackrf.rules" /etc/udev/rules.d/53-hackrf.rules
  if [[ -f "$STAGING/packaging/journald-websdr.conf" ]]; then
    mkdir -p /etc/systemd/journald.conf.d
    install -m 644 "$STAGING/packaging/journald-websdr.conf" /etc/systemd/journald.conf.d/websdr.conf
  fi
  udevadm control --reload-rules 2>/dev/null || true
  udevadm trigger 2>/dev/null || true
fi

# apt-Laufzeit für NumPy/HackRF (idempotent, offline-tolerant)
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get install -y libopenblas0 \
    hackrf soapysdr-module-hackrf python3-soapysdr soapysdr-tools \
    soapysdr-module-airspy airspy \
    soapysdr-module-lms7 limesuite-udev \
    soapysdr-module-bladerf \
    rtl-sdr librtlsdr0 \
    2>/dev/null || true
  apt-get install -y soapysdr-module-airspyhf 2>/dev/null || true
  apt-get install -y bladerf 2>/dev/null || true
fi

# Touchdisplay/USB-Audio: Pakete, SPI/I2C (config.txt), Gruppen, udev – idempotent
if [[ -f "$STAGING/packaging/setup-display-hw.sh" ]]; then
  bash "$STAGING/packaging/setup-display-hw.sh" "$USER_NAME" || true
fi

# systemd-Unit Display + sudoers nachziehen
if [[ -d "$STAGING/packaging" ]]; then
  subst_unit() {
    # Wichtig: zuerst Home-Pfad ersetzen (noch mit __WEBSDR_USER__), danach User.
    # Sonst wird …/websdr nach der User-Ersetzung nicht mehr auf APP_HOME (aufzeichnen) gemappt.
    sed -e "s|/home/__WEBSDR_USER__/websdr|${APP_HOME}|g" \
        -e "s|/home/__WEBSDR_USER__/aufzeichnen|${APP_HOME}|g" \
        -e "s|__WEBSDR_USER__|${USER_NAME}|g" \
        "$1"
  }
  if [[ -f "$STAGING/packaging/systemd/websdr-display.service" ]]; then
    subst_unit "$STAGING/packaging/systemd/websdr-display.service" \
      > "/etc/systemd/system/${PREFIX}-display.service"
  fi
  if [[ -f "$STAGING/packaging/sudoers-websdr.in" ]]; then
    subst_unit "$STAGING/packaging/sudoers-websdr.in" > /etc/sudoers.d/websdr
    chmod 440 /etc/sudoers.d/websdr
    visudo -cf /etc/sudoers.d/websdr >/dev/null 2>&1 || true
  fi
fi

# HackRF/Soapy: venv muss System-Site sehen
if [[ -f "$APP_HOME/venv/pyvenv.cfg" ]]; then
  if grep -q '^include-system-site-packages' "$APP_HOME/venv/pyvenv.cfg"; then
    sed -i 's/^include-system-site-packages.*/include-system-site-packages = true/' \
      "$APP_HOME/venv/pyvenv.cfg"
  else
    printf '\ninclude-system-site-packages = true\n' >> "$APP_HOME/venv/pyvenv.cfg"
  fi
  chown "${USER_NAME}:${USER_NAME}" "$APP_HOME/venv/pyvenv.cfg"
fi

chown -R "${USER_NAME}:${USER_NAME}" "$APP_HOME"
chmod +x "$APP_HOME/bin/"*.sh 2>/dev/null || true

systemctl daemon-reload
# Upload/Empfang sofort; Web verzögert, damit die Apply-HTTP-Antwort noch ankommt
# (sonst leere Browserseite, weil Waitress mitten in der Antwort stirbt).
systemctl restart "${PREFIX}-upload.service" "${PREFIX}-multi-rx.service" || true
# Display nur wenn aktiviert
if [[ -f "$APP_HOME/config.json" ]] && python3 -c "
import json,sys
c=json.load(open(sys.argv[1]))
sys.exit(0 if ((c.get('local_audio') or {}).get('enabled') or (c.get('touchdisplay') or {}).get('enabled')) else 1)
" "$APP_HOME/config.json" 2>/dev/null; then
  systemctl enable "${PREFIX}-display.service" 2>/dev/null || true
  systemctl reset-failed "${PREFIX}-display.service" 2>/dev/null || true
  systemctl restart "${PREFIX}-display.service" || true
else
  systemctl disable --now "${PREFIX}-display.service" 2>/dev/null || true
  systemctl reset-failed "${PREFIX}-display.service" 2>/dev/null || true
fi
nohup bash -c "sleep 8; systemctl restart '${PREFIX}-web.service' || true" >/dev/null 2>&1 &

rm -rf "$STAGING"
echo "Update angewendet (${APP_HOME}, ${PREFIX}). Web-Neustart in ~8s."

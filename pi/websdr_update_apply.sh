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
WEBSDR_HOME="${HOME_DIR}/websdr"

if [[ ! -d "$STAGING/bin" || ! -d "$STAGING/site" ]]; then
  echo "Staging unvollständig: $STAGING"
  exit 1
fi

systemctl stop websdr-multi-rx.service websdr-upload.service || true
# Web kurz laufen lassen bis Replace fertig – dann restart

rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$STAGING/bin/" "$WEBSDR_HOME/bin/"
rsync -a --delete "$STAGING/site/" "$WEBSDR_HOME/site/"
if [[ -f "$STAGING/VERSION" ]]; then
  install -m 644 "$STAGING/VERSION" "$WEBSDR_HOME/VERSION"
fi
if [[ -f "$STAGING/requirements.txt" ]]; then
  install -m 644 "$STAGING/requirements.txt" "$WEBSDR_HOME/requirements.txt"
  sudo -u "$USER_NAME" "$WEBSDR_HOME/venv/bin/pip" install -r "$WEBSDR_HOME/requirements.txt" || true
fi

# OS-Packaging nachziehen (idempotent)
if [[ -d "$STAGING/packaging" ]]; then
  [[ -f "$STAGING/packaging/blacklist-rtl-dvb.conf" ]] && \
    install -m 644 "$STAGING/packaging/blacklist-rtl-dvb.conf" /etc/modprobe.d/blacklist-rtl-dvb.conf
  [[ -f "$STAGING/packaging/99-websdr-rtl-sdr.rules" ]] && \
    install -m 644 "$STAGING/packaging/99-websdr-rtl-sdr.rules" /etc/udev/rules.d/99-websdr-rtl-sdr.rules
  [[ -f "$STAGING/packaging/journald-websdr.conf" ]] && \
    install -m 644 "$STAGING/packaging/journald-websdr.conf" /etc/systemd/journald.conf.d/websdr.conf
fi

chown -R "${USER_NAME}:${USER_NAME}" "$WEBSDR_HOME"
chmod +x "$WEBSDR_HOME/bin/"*.sh 2>/dev/null || true

systemctl daemon-reload
systemctl restart websdr-web.service websdr-upload.service websdr-multi-rx.service || true

rm -rf "$STAGING"
echo "Update angewendet."

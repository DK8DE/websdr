#!/bin/bash
# WebSDR – Hardware-Voraussetzungen für Touchdisplay (SPI/I2C/GPIO) und USB-Audio.
# Idempotent. Wird von install/install.sh UND pi/websdr_update_apply.sh aufgerufen.
# Aufruf: setup-display-hw.sh <benutzer>
# Exit 0 immer; setzt /var/run/websdr-reboot-needed wenn ein Neustart nötig ist.
set -u

USER_NAME="${1:-}"
REBOOT=0

log() { echo "[display-hw] $*"; }

export DEBIAN_FRONTEND=noninteractive

# ---------- Pakete (einzeln, fehlertolerant: auf Nicht-Pi-Debian können welche fehlen) ----------
if command -v apt-get >/dev/null 2>&1; then
  for pkg in alsa-utils i2c-tools python3-spidev python3-smbus2 python3-lgpio \
             python3-gpiozero python3-pil; do
    if ! dpkg -s "$pkg" >/dev/null 2>&1; then
      apt-get install -y "$pkg" >/dev/null 2>&1 \
        && log "Paket installiert: $pkg" \
        || log "WARNUNG: Paket $pkg nicht installierbar (Display-Funktion evtl. eingeschränkt)"
    fi
  done
fi

# ---------- Gruppen + udev (Fallback für Systeme ohne Raspberry-Pi-Regeln) ----------
for grp in audio spi i2c gpio; do
  getent group "$grp" >/dev/null 2>&1 || groupadd --system "$grp" 2>/dev/null || true
  if [[ -n "$USER_NAME" ]]; then
    usermod -aG "$grp" "$USER_NAME" 2>/dev/null || true
  fi
done

HERE="$(cd "$(dirname "$0")" && pwd)"
if [[ -f "$HERE/99-websdr-display.rules" ]]; then
  install -m 644 "$HERE/99-websdr-display.rules" /etc/udev/rules.d/99-websdr-display.rules
  udevadm control --reload-rules 2>/dev/null || true
  udevadm trigger --subsystem-match=spidev --subsystem-match=i2c-dev 2>/dev/null || true
fi

# ---------- Raspberry Pi: SPI + I2C im Device-Tree aktivieren ----------
IS_PI=0
if [[ -r /proc/device-tree/model ]] && tr -d '\0' < /proc/device-tree/model | grep -qi 'raspberry pi'; then
  IS_PI=1
fi

if [[ "$IS_PI" -eq 1 ]]; then
  CFG=""
  for c in /boot/firmware/config.txt /boot/config.txt; do
    [[ -f "$c" ]] && { CFG="$c"; break; }
  done
  if [[ -n "$CFG" ]]; then
    enable_param() {
      local key="$1"   # z. B. spi / i2c_arm
      if grep -Eq "^[[:space:]]*dtparam=${key}=(on|1|yes|true)" "$CFG"; then
        return 0
      fi
      if grep -Eq "^[[:space:]]*#?[[:space:]]*dtparam=${key}=" "$CFG"; then
        # vorhandene (auskommentierte oder off) Zeile aktivieren
        sed -i -E "s|^[[:space:]]*#?[[:space:]]*dtparam=${key}=.*|dtparam=${key}=on|" "$CFG"
      else
        # vor erstem [section]-Block (außer [all]) einfügen -> einfach am Ende unter [all]
        if ! grep -q '^\[all\]' "$CFG"; then
          printf '\n[all]\n' >> "$CFG"
        fi
        printf 'dtparam=%s=on\n' "$key" >> "$CFG"
      fi
      log "$CFG: dtparam=${key}=on gesetzt"
      REBOOT=1
    }
    [[ -f "$CFG.websdr-bak" ]] || cp -a "$CFG" "$CFG.websdr-bak" 2>/dev/null || true
    enable_param spi
    enable_param i2c_arm
  else
    log "WARNUNG: config.txt nicht gefunden – SPI/I2C bitte per raspi-config aktivieren"
  fi

  # i2c-dev Modul (stellt /dev/i2c-N bereit) beim Boot laden
  mkdir -p /etc/modules-load.d
  if [[ ! -f /etc/modules-load.d/websdr-display.conf ]]; then
    printf 'i2c-dev\nspidev\n' > /etc/modules-load.d/websdr-display.conf
    log "Module i2c-dev/spidev für Autoload eingetragen"
  fi
  modprobe i2c-dev 2>/dev/null || true
  modprobe spidev 2>/dev/null || true

  if [[ ! -e /dev/spidev0.0 || ! -e /dev/i2c-1 ]]; then
    REBOOT=1
  fi
else
  log "Kein Raspberry Pi erkannt – SPI/I2C-Konfiguration übersprungen"
fi

if [[ "$REBOOT" -eq 1 ]]; then
  touch /var/run/websdr-reboot-needed 2>/dev/null || true
  log "HINWEIS: Neustart nötig, damit SPI/I2C aktiv werden (sudo reboot)."
fi
exit 0

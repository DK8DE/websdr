#!/bin/bash
# Swap dauerhaft aus; bei genug RAM (≥3 GiB) 1G-tmpfs /mnt/websdr-ram,
# sonst Aufnahmen auf SD (kein Ramdisk-Mount / fstab-Eintrag entfernen).
# Usage (root): storage_ram_swap.sh [USER] [SD_RECORDINGS_DIR]
# Idempotent – Install und Update.
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "root erforderlich" >&2
  exit 1
fi

USER_NAME="${1:-}"
if [[ -z "$USER_NAME" ]]; then
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    USER_NAME="$SUDO_USER"
  else
    USER_NAME="$(logname 2>/dev/null || echo pi)"
  fi
fi
if ! id "$USER_NAME" &>/dev/null; then
  echo "unbekannter User: $USER_NAME" >&2
  exit 2
fi
UID_NUM="$(id -u "$USER_NAME")"
GID_NUM="$(id -g "$USER_NAME")"
USER_HOME="$(getent passwd "$USER_NAME" | cut -d: -f6)"
SD_REC="${2:-}"
if [[ -z "$SD_REC" ]]; then
  if [[ -d "${USER_HOME}/websdr" ]]; then
    SD_REC="${USER_HOME}/websdr/recordings"
  elif [[ -d "${USER_HOME}/aufzeichnen" ]]; then
    SD_REC="${USER_HOME}/aufzeichnen/recordings"
  else
    SD_REC="${USER_HOME}/websdr/recordings"
  fi
fi

FSTAB="/etc/fstab"
RAM_MNT="/mnt/websdr-ram"
RAM_BEGIN="# BEGIN websdr-ram"
RAM_END="# END websdr-ram"
SWAP_BEGIN="# BEGIN websdr-noswap"
SWAP_END="# END websdr-noswap"

# Weniger als 3 GiB Gesamtspeicher → keine Ramdisk (SD-Aufnahmen)
MIN_RAM_KB=$((3 * 1024 * 1024))
MEM_KB="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
WANT_RAMDISK=1
if [[ -z "$MEM_KB" || "$MEM_KB" -lt "$MIN_RAM_KB" ]]; then
  WANT_RAMDISK=0
fi
MEM_MB=$((MEM_KB / 1024))
echo "RAM: ${MEM_MB} MiB (Schwelle Ramdisk: ≥$((MIN_RAM_KB / 1024)) MiB) → $(
  [[ "$WANT_RAMDISK" -eq 1 ]] && echo "Ramdisk" || echo "SD-Aufnahmen"
)"

remove_block() {
  local begin="$1" end="$2" tmp
  tmp=$(mktemp)
  awk -v b="$begin" -v e="$end" '
    $0==b {skip=1; next}
    $0==e {skip=0; next}
    !skip {print}
  ' "$FSTAB" > "$tmp"
  mv "$tmp" "$FSTAB"
}

echo "== Swap aus =="
swapoff -a 2>/dev/null || true
if systemctl list-unit-files dphys-swapfile.service &>/dev/null; then
  systemctl disable --now dphys-swapfile.service 2>/dev/null || true
  systemctl mask dphys-swapfile.service 2>/dev/null || true
  echo "dphys-swapfile: disabled+masked"
fi
if [[ -f /etc/dphys-swapfile ]]; then
  if grep -q '^CONF_SWAPSIZE=' /etc/dphys-swapfile; then
    sed -i 's/^CONF_SWAPSIZE=.*/CONF_SWAPSIZE=0/' /etc/dphys-swapfile
  else
    echo 'CONF_SWAPSIZE=0' >> /etc/dphys-swapfile
  fi
fi

tmp=$(mktemp)
awk '
  /^[[:space:]]*#/ { print; next }
  /^[[:space:]]*$/ { print; next }
  $3 == "swap" {
    if ($0 ~ /^[[:space:]]*#/) { print; next }
    print "# websdr: swap disabled: " $0
    next
  }
  { print }
' "$FSTAB" > "$tmp"
mv "$tmp" "$FSTAB"

remove_block "$SWAP_BEGIN" "$SWAP_END"
{
  cat "$FSTAB"
  echo "$SWAP_BEGIN"
  echo "# WebSDR: Swap dauerhaft deaktiviert (kein dphys-swapfile / keine swap-Partition)"
  echo "$SWAP_END"
} > /etc/fstab.new
mv /etc/fstab.new "$FSTAB"
echo "fstab: swap-Zeilen deaktiviert"

if [[ "$WANT_RAMDISK" -eq 1 ]]; then
  echo "== Ramdisk ${RAM_MNT} (tmpfs 1G) =="
  mkdir -p "$RAM_MNT"
  chown "${USER_NAME}:${USER_NAME}" "$RAM_MNT" || true
  remove_block "$RAM_BEGIN" "$RAM_END"
  {
    cat "$FSTAB"
    echo "$RAM_BEGIN"
    echo "tmpfs ${RAM_MNT} tmpfs size=1G,mode=0755,uid=${UID_NUM},gid=${GID_NUM},noatime 0 0"
    echo "$RAM_END"
  } > /etc/fstab.new
  mv /etc/fstab.new "$FSTAB"

  if findmnt "$RAM_MNT" &>/dev/null; then
    mount -o remount,size=1G,mode=0755,uid="${UID_NUM}",gid="${GID_NUM}",noatime "$RAM_MNT" 2>/dev/null \
      || echo "Hinweis: Remount übersprungen (bereits gemountet)"
  else
    mount "$RAM_MNT" || mount -t tmpfs -o "size=1G,mode=0755,uid=${UID_NUM},gid=${GID_NUM},noatime" tmpfs "$RAM_MNT"
  fi
  chown "${USER_NAME}:${USER_NAME}" "$RAM_MNT" || true
  chmod 755 "$RAM_MNT" || true
  echo "OK: swap=$( { swapon --show --noheadings 2>/dev/null | wc -l; } || echo 0 ) Zeilen; ramdisk:"
  findmnt -no TARGET,FSTYPE,OPTIONS "$RAM_MNT" || df -h "$RAM_MNT"
  echo "WEBSDR_RECORDINGS_TARGET=${RAM_MNT}"
  echo "WEBSDR_WANT_RAMDISK=1"
else
  echo "== Wenig RAM: keine Ramdisk, Aufnahmen auf SD (${SD_REC}) =="
  remove_block "$RAM_BEGIN" "$RAM_END"
  mkdir -p "$SD_REC"
  chown "${USER_NAME}:${USER_NAME}" "$SD_REC" || true
  chmod 755 "$SD_REC" || true

  if findmnt "$RAM_MNT" &>/dev/null; then
    echo "Bestehende Ramdisk → SD spiegeln (falls Dateien vorhanden) …"
    rsync -a --ignore-errors "${RAM_MNT}/" "${SD_REC}/" 2>/dev/null || true
    chown -R "${USER_NAME}:${USER_NAME}" "$SD_REC" 2>/dev/null || true
    if umount "$RAM_MNT" 2>/dev/null; then
      echo "Ramdisk ausgehängt: $RAM_MNT"
    else
      echo "WARNUNG: $RAM_MNT noch belegt – nach Reboot ohne fstab-Eintrag weg. Config zeigt bereits auf SD." >&2
    fi
  fi
  # leeres Mountpoint-Verzeichnis belassen (kein tmpfs)
  mkdir -p "$RAM_MNT" 2>/dev/null || true
  echo "OK: swap aus; recordings → ${SD_REC} (SD)"
  echo "WEBSDR_RECORDINGS_TARGET=${SD_REC}"
  echo "WEBSDR_WANT_RAMDISK=0"
fi

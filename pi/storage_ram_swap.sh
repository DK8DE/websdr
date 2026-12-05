#!/bin/bash
# Swap dauerhaft aus + 1G-tmpfs für Aufnahmen (/mnt/websdr-ram).
# Usage (root): storage_ram_swap.sh [USER]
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
FSTAB="/etc/fstab"
RAM_MNT="/mnt/websdr-ram"
RAM_BEGIN="# BEGIN websdr-ram"
RAM_END="# END websdr-ram"
SWAP_BEGIN="# BEGIN websdr-noswap"
SWAP_END="# END websdr-noswap"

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
# dphys-swapfile Config (falls vorhanden) auf 0
if [[ -f /etc/dphys-swapfile ]]; then
  if grep -q '^CONF_SWAPSIZE=' /etc/dphys-swapfile; then
    sed -i 's/^CONF_SWAPSIZE=.*/CONF_SWAPSIZE=0/' /etc/dphys-swapfile
  else
    echo 'CONF_SWAPSIZE=0' >> /etc/dphys-swapfile
  fi
fi

# Aktive Swap-Zeilen in fstab auskommentieren (einmalig, außerhalb unseres Markers)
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
  # bereits gemountet – Optionen ggf. neu (Remount size)
  mount -o remount,size=1G,mode=0755,uid="${UID_NUM}",gid="${GID_NUM}",noatime "$RAM_MNT" 2>/dev/null \
    || echo "Hinweis: Remount übersprungen (bereits gemountet)"
else
  mount "$RAM_MNT" || mount -t tmpfs -o "size=1G,mode=0755,uid=${UID_NUM},gid=${GID_NUM},noatime" tmpfs "$RAM_MNT"
fi
chown "${USER_NAME}:${USER_NAME}" "$RAM_MNT" || true
chmod 755 "$RAM_MNT" || true

echo "OK: swap=$( { swapon --show --noheadings 2>/dev/null | wc -l; } || echo 0 ) Zeilen; ramdisk:"
findmnt -no TARGET,FSTYPE,OPTIONS "$RAM_MNT" || df -h "$RAM_MNT"

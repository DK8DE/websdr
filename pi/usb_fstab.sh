#!/bin/bash
# Persistente fstab-Zeile für WebSDR-USB (nur von sudoers erlaubt).
# Usage: usb_fstab.sh install <UUID> <mount> <fstype> <opts>
set -euo pipefail
ACTION="${1:-}"
MARKER_BEGIN="# BEGIN websdr-usb"
MARKER_END="# END websdr-usb"
FSTAB="/etc/fstab"

if [[ "$ACTION" != "install" ]]; then
  echo "usage: install UUID MOUNT FSTYPE OPTS" >&2
  exit 2
fi
UUID="${2:?}"
MOUNT="${3:?}"
FSTYPE="${4:?}"
OPTS="${5:?}"

# Keine System-SD
if [[ "$UUID" == "E5F3-963F" ]] || [[ "$MOUNT" == /boot* ]]; then
  echo "verweigert: Systempartition" >&2
  exit 3
fi

mkdir -p "$MOUNT"
TMP=$(mktemp)
# alte Markierung entfernen
awk -v b="$MARKER_BEGIN" -v e="$MARKER_END" '
  $0==b {skip=1; next}
  $0==e {skip=0; next}
  !skip {print}
' "$FSTAB" > "$TMP"

{
  cat "$TMP"
  echo "$MARKER_BEGIN"
  echo "UUID=$UUID $MOUNT $FSTYPE $OPTS 0 0"
  echo "$MARKER_END"
} > /etc/fstab.new
mv /etc/fstab.new "$FSTAB"
rm -f "$TMP"
echo "fstab updated"

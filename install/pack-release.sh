#!/bin/bash
# Lokales Release-Paket (wie CI)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
V="$(tr -d '[:space:]' < "$ROOT/VERSION")"
STAGE="websdr-${V}"
OUT="$ROOT/dist"
rm -rf "$OUT/$STAGE"
mkdir -p "$OUT/$STAGE"
rsync -a \
  --exclude '.git' --exclude 'dist' --exclude '__pycache__' \
  --exclude 'EINRICHTUNG.md' --exclude 'pi/config.json' \
  --exclude 'pi/sdr_config.env' --exclude '_migrate_websdr.py' \
  --exclude '*.pyc' --exclude '.cursor' \
  "$ROOT/" "$OUT/$STAGE/"
cd "$OUT"
tar czf "websdr-${V}.tar.gz" "$STAGE"
sha256sum "websdr-${V}.tar.gz" > "websdr-${V}.tar.gz.sha256"
echo "Fertig: $OUT/websdr-${V}.tar.gz"

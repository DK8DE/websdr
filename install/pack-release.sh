#!/bin/bash
# Lokales Release-Paket (wie CI)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
V="$(tr -d '[:space:]' < "$ROOT/VERSION")"
STAGE="websdr-${V}"
OUT="$ROOT/dist"
rm -rf "$OUT/$STAGE"
mkdir -p "$OUT/$STAGE"

# PDFs optional (Docker + Pandoc); Fehler sollen das tar.gz nicht blockieren
if [[ -x "$ROOT/docs/build-pdf.sh" ]] && command -v docker >/dev/null 2>&1; then
  "$ROOT/docs/build-pdf.sh" "$V" || echo "Hinweis: PDF-Build fehlgeschlagen – nur Markdown im Paket."
fi

rsync -a \
  --exclude '.git' --exclude 'dist' --exclude '__pycache__' \
  --exclude 'EINRICHTUNG.md' --exclude 'pi/config.json' \
  --exclude 'pi/sdr_config.env' --exclude '_migrate_websdr.py' \
  --exclude '*.pyc' --exclude '.cursor' \
  "$ROOT/" "$OUT/$STAGE/"
# Fertige PDFs ins Paket (falls erzeugt)
mkdir -p "$OUT/$STAGE/docs"
cp -f "$OUT/websdr-handbuch-${V}-de.pdf" "$OUT/$STAGE/docs/" 2>/dev/null || true
cp -f "$OUT/websdr-manual-${V}-en.pdf" "$OUT/$STAGE/docs/" 2>/dev/null || true
cd "$OUT"
tar czf "websdr-${V}.tar.gz" "$STAGE"
sha256sum "websdr-${V}.tar.gz" > "websdr-${V}.tar.gz.sha256"
cp -f "$ROOT/install/install-websdr.sh" "$OUT/install-websdr.sh"
chmod +x "$OUT/install-websdr.sh"
echo "Fertig: $OUT/websdr-${V}.tar.gz"
echo "Bootstrap: $OUT/install-websdr.sh"

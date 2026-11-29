#!/usr/bin/env bash
# Markdown-Handbücher → PDF (Pandoc/LaTeX per Docker).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
V="${1:-}"
if [[ -z "$V" ]]; then
  V="$(tr -d '[:space:]' < "$ROOT/VERSION" 2>/dev/null || echo "dev")"
fi
OUT="$ROOT/dist"
mkdir -p "$OUT"

IMG="${WEBSDR_PANDOC_IMAGE:-pandoc/latex:3.5}"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker fehlt – PDF-Build übersprungen." >&2
  exit 1
fi

build_one() {
  local src="$1"
  local name="$2"
  local lang="$3"
  local title="$4"
  echo "PDF: $OUT/$name"
  docker run --rm \
    -v "$ROOT:/data" \
    -w /data \
    "$IMG" \
    "$src" \
    -o "/data/dist/$name" \
    --from markdown \
    --pdf-engine=xelatex \
    -V geometry:margin=2.2cm \
    -V documentclass=article \
    -V fontsize=11pt \
    -V colorlinks=true \
    -V linkcolor=black \
    -V urlcolor=blue \
    -V toccolor=black \
    -V lang="$lang" \
    --metadata title="$title" \
    --toc --toc-depth=2 \
    -f markdown-yaml_metadata_block
}

build_one "docs/manual-de.md" "websdr-handbuch-${V}-de.pdf" "de" "WebSDR Bedienungsanleitung"
build_one "docs/manual-en.md" "websdr-manual-${V}-en.pdf" "en" "WebSDR User Manual"
echo "Fertig:"
ls -la "$OUT"/websdr-handbuch-"${V}"-de.pdf "$OUT"/websdr-manual-"${V}"-en.pdf

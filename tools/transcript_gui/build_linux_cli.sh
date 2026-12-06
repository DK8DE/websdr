#!/usr/bin/env bash
# Linux-CLI-Paket (ohne PySide6, Textual-Setup + run/status).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
GUI="$ROOT/tools/transcript_gui"
BIN_LINUX="$ROOT/tools/bin/linux"
BIN="$ROOT/tools/bin"
STAGING="$GUI/_staging_bin"
DIST="$ROOT/dist"
OUT_NAME="Aufzeichnen-Transcript-cli"

export TRANSCRIPT_GUI_SLIM="${TRANSCRIPT_GUI_SLIM:-1}"

cd "$ROOT"
echo "== Repo: $ROOT  CLI slim=$TRANSCRIPT_GUI_SLIM"

python3 -m pip install -q -U pip
python3 -m pip install -q -r "$GUI/requirements-cli.txt"
python3 -m pip install -q "pyinstaller>=6.3"

mkdir -p "$BIN_LINUX" "$BIN"
if [[ ! -x "$BIN_LINUX/ffmpeg" && ! -x "$BIN/ffmpeg" ]]; then
  chmod +x "$GUI/ci_fetch_bins.sh"
  "$GUI/ci_fetch_bins.sh"
fi
FFMPEG=""
for c in "$BIN_LINUX/ffmpeg" "$BIN/ffmpeg"; do
  [[ -x "$c" ]] && FFMPEG="$c" && break
done
[[ -n "$FFMPEG" ]] || { echo "ffmpeg fehlt"; exit 1; }

rm -rf "$STAGING"
mkdir -p "$STAGING"
cp -f "$FFMPEG" "$STAGING/ffmpeg"
chmod +x "$STAGING/ffmpeg"
mkdir -p "$BIN"
cp -f "$STAGING/ffmpeg" "$BIN/ffmpeg"
chmod +x "$BIN/ffmpeg"

WORK="$GUI/build_pyi_cli"
mkdir -p "$WORK"
python3 -m PyInstaller --noconfirm --clean \
  --distpath "$DIST" --workpath "$WORK" \
  "$GUI/Aufzeichnen-Transcript-cli.spec"

OUT="$DIST/$OUT_NAME"
test -x "$OUT/$OUT_NAME" || test -f "$OUT/$OUT_NAME"

python3 "$GUI/prune_bundle.py" "$OUT"

cp -f "$GUI/dist_readme_cli.md" "$OUT/README.md"

cat > "$OUT/Aufzeichnen-Transcript-cli.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export LD_LIBRARY_PATH="$HERE:${HERE}/_internal:${HERE}/_internal/bin:${LD_LIBRARY_PATH:-}"
export HF_HOME="${HF_HOME:-$HERE/hf_cache}"
export HUGGINGFACE_HUB_CACHE="${HUGGINGFACE_HUB_CACHE:-$HF_HOME/hub}"
exec "$HERE/Aufzeichnen-Transcript-cli" "$@"
EOF
chmod +x "$OUT/Aufzeichnen-Transcript-cli.sh" "$OUT/$OUT_NAME" || true

BYTES=$(du -sb "$OUT" | awk '{print $1}')
echo "CLI-Paketgröße (unpacked): $((BYTES/1024/1024)) MB"

TAR="$DIST/${OUT_NAME}-linux-x64.tar.gz"
rm -f "$TAR"
tar -C "$DIST" -czf "$TAR" "$OUT_NAME"
TAR_BYTES=$(stat -c%s "$TAR" 2>/dev/null || stat -f%z "$TAR")
echo "Fertig: $OUT"
echo "Tar: $TAR ($((TAR_BYTES/1024/1024)) MB)"
if [[ "$TAR_BYTES" -ge 2147483648 ]]; then
  echo "ERROR: Artefakt >= 2 GiB" >&2
  exit 1
fi
rm -rf "$STAGING"
echo "Start: $OUT/Aufzeichnen-Transcript-cli.sh setup|run|status"

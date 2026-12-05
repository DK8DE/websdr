#!/usr/bin/env bash
# Baut das selbstständige Linux-Paket (PyInstaller onedir).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
GUI="$ROOT/tools/transcript_gui"
BIN_LINUX="$ROOT/tools/bin/linux"
MODELS="$ROOT/tools/models"
DIST="$ROOT/dist"
OUT_NAME="Aufzeichnen-Transcript"

cd "$ROOT"
echo "== Repo: $ROOT"

python3 -m pip install -q -U pip
python3 -m pip install -q -r "$GUI/requirements.txt"
python3 -m pip install -q "pyinstaller>=6.3"

mkdir -p "$MODELS" "$BIN_LINUX"
GGML_BASE="https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
for m in tiny base small; do
  if [[ ! -f "$MODELS/ggml-$m.bin" ]]; then
    echo "Download ggml-$m.bin ..."
    curl -fsSL -o "$MODELS/ggml-$m.bin" "$GGML_BASE/ggml-$m.bin" || echo "WARN: ggml-$m.bin fehlt"
  fi
done

if [[ ! -x "$BIN_LINUX/ffmpeg" || ( ! -x "$BIN_LINUX/whisper-cli" && ! -x "$BIN_LINUX/whisper-cli.bin" ) ]]; then
  echo "Runtime-Binaries fehlen – ci_fetch_bins.sh ..."
  chmod +x "$GUI/ci_fetch_bins.sh"
  "$GUI/ci_fetch_bins.sh"
fi
if [[ ! -x "$BIN_LINUX/ffmpeg" ]]; then
  echo "ERROR: $BIN_LINUX/ffmpeg fehlt – siehe tools/bin/linux/README.md" >&2
  exit 1
fi
if [[ ! -x "$BIN_LINUX/whisper-cli" && ! -x "$BIN_LINUX/whisper-cli.bin" ]]; then
  echo "ERROR: $BIN_LINUX/whisper-cli fehlt – siehe tools/bin/linux/README.md" >&2
  exit 1
fi

# Dev-Pfad: engines nutzt tools/bin/linux wenn vorhanden.
# Spec packt tools/bin – deshalb Symlink/Kopie nach tools/bin für den Build:
mkdir -p "$ROOT/tools/bin"
cp -a "$BIN_LINUX/." "$ROOT/tools/bin/" || true

export HF_HOME="$GUI/hf_cache"
export HUGGINGFACE_HUB_CACHE="$HF_HOME/hub"
mkdir -p "$HF_HOME"
python3 - <<'PY'
from faster_whisper import WhisperModel
for m in ("tiny", "base", "small"):
    print("load", m)
    WhisperModel(m, device="cpu", compute_type="int8")
print("ok")
PY

WORK="$GUI/build_pyi"
mkdir -p "$WORK"
python3 -m PyInstaller --noconfirm --clean \
  --distpath "$DIST" \
  --workpath "$WORK" \
  "$GUI/Aufzeichnen-Transcript.spec"

OUT="$DIST/$OUT_NAME"
test -x "$OUT/$OUT_NAME" || test -f "$OUT/$OUT_NAME"

cp -a "$MODELS" "$OUT/models"
if [[ -d "$HF_HOME" ]]; then
  cp -a "$HF_HOME" "$OUT/hf_cache"
fi
cp -f "$GUI/dist_readme.md" "$OUT/README.md"

# Startskript mit LD_LIBRARY_PATH
cat > "$OUT/Aufzeichnen-Transcript.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export LD_LIBRARY_PATH="$HERE:${HERE}/_internal:${HERE}/_internal/bin:${LD_LIBRARY_PATH:-}"
# nvidia pip layout falls vorhanden
for d in "$HERE"/nvidia/*/bin "$HERE"/_internal/nvidia/*/bin; do
  [[ -d "$d" ]] && LD_LIBRARY_PATH="$d:$LD_LIBRARY_PATH"
done
export LD_LIBRARY_PATH
export HF_HOME="${HF_HOME:-$HERE/hf_cache}"
export HUGGINGFACE_HUB_CACHE="${HUGGINGFACE_HUB_CACHE:-$HF_HOME/hub}"
exec "$HERE/Aufzeichnen-Transcript" "$@"
EOF
chmod +x "$OUT/Aufzeichnen-Transcript.sh" "$OUT/$OUT_NAME" || true

# tar.gz für GitHub Release
TAR="$DIST/${OUT_NAME}-linux-x64.tar.gz"
rm -f "$TAR"
tar -C "$DIST" -czf "$TAR" "$OUT_NAME"
echo "Fertig: $OUT"
echo "Tar: $TAR"
echo "Start: $OUT/Aufzeichnen-Transcript.sh"

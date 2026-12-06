#!/usr/bin/env bash
# Linux-Paket möglichst klein (Slim = CI / TRANSCRIPT_GUI_SLIM=1).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
GUI="$ROOT/tools/transcript_gui"
BIN_LINUX="$ROOT/tools/bin/linux"
BIN="$ROOT/tools/bin"
MODELS="$ROOT/tools/models"
STAGING="$GUI/_staging_bin"
DIST="$ROOT/dist"
OUT_NAME="Aufzeichnen-Transcript"

SLIM=0
if [[ "${TRANSCRIPT_GUI_SLIM:-}" == "1" || "${GITHUB_ACTIONS:-}" == "true" ]]; then
  SLIM=1
  export TRANSCRIPT_GUI_SLIM=1
fi

cd "$ROOT"
echo "== Repo: $ROOT  slim=$SLIM"

python3 -m pip install -q -U pip
if [[ "$SLIM" == "1" ]]; then
  python3 -m pip install -q -r "$GUI/requirements-slim.txt"
else
  python3 -m pip install -q -r "$GUI/requirements.txt"
fi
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

if [[ "$SLIM" != "1" ]]; then
  for c in "$BIN_LINUX/ffprobe" "$BIN/ffprobe"; do
    [[ -x "$c" ]] && cp -f "$c" "$STAGING/ffprobe" && chmod +x "$STAGING/ffprobe" && break
  done
  for c in "$BIN_LINUX/whisper-cli" "$BIN/whisper-cli"; do
    if [[ -x "$c" ]]; then
      cp -f "$c" "$STAGING/whisper-cli"
      chmod +x "$STAGING/whisper-cli"
      find "$(dirname "$c")" -maxdepth 1 -type f \( -name 'lib*.so*' -o -name '*.so*' \) \
        -exec cp -a {} "$STAGING/" \; || true
      break
    fi
  done
  mkdir -p "$MODELS"
  GGML_BASE="https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
  for m in tiny base small; do
    [[ -f "$MODELS/ggml-$m.bin" ]] || curl -fsSL -o "$MODELS/ggml-$m.bin" "$GGML_BASE/ggml-$m.bin" || true
  done
  export HF_HOME="$GUI/hf_cache"
  export HUGGINGFACE_HUB_CACHE="$HF_HOME/hub"
  mkdir -p "$HF_HOME"
  python3 - <<'PY'
from faster_whisper import WhisperModel
for m in ("tiny", "base", "small"):
    print("load", m); WhisperModel(m, device="cpu", compute_type="int8")
print("ok")
PY
fi

# Dev-Lookup: engines nutzt tools/bin – minimale Kopie für Non-Staging-Pfad
mkdir -p "$BIN"
cp -f "$STAGING/ffmpeg" "$BIN/ffmpeg"
chmod +x "$BIN/ffmpeg"

WORK="$GUI/build_pyi"
mkdir -p "$WORK"
python3 -m PyInstaller --noconfirm --clean \
  --distpath "$DIST" --workpath "$WORK" \
  "$GUI/Aufzeichnen-Transcript.spec"

OUT="$DIST/$OUT_NAME"
test -x "$OUT/$OUT_NAME" || test -f "$OUT/$OUT_NAME"

if [[ "$SLIM" != "1" ]]; then
  mkdir -p "$OUT/models"
  for m in tiny base small; do
    [[ -f "$MODELS/ggml-$m.bin" ]] && cp -f "$MODELS/ggml-$m.bin" "$OUT/models/"
  done
  [[ -d "$GUI/hf_cache" ]] && cp -a "$GUI/hf_cache" "$OUT/hf_cache"
  python3 "$GUI/prune_bundle.py" "$OUT" --keep-whisper
else
  python3 "$GUI/prune_bundle.py" "$OUT"
fi

cp -f "$GUI/dist_readme.md" "$OUT/README.md"

# PNG-Icon für Fenster + Desktop-Datei (kein .ico unter Linux)
if [[ -f "$GUI/assets/app.png" ]]; then
  mkdir -p "$OUT/assets"
  cp -f "$GUI/assets/app.png" "$OUT/assets/app.png"
fi

cat > "$OUT/Aufzeichnen-Transcript.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export LD_LIBRARY_PATH="$HERE:${HERE}/_internal:${HERE}/_internal/bin:${LD_LIBRARY_PATH:-}"
export HF_HOME="${HF_HOME:-$HERE/hf_cache}"
export HUGGINGFACE_HUB_CACHE="${HUGGINGFACE_HUB_CACHE:-$HF_HOME/hub}"
exec "$HERE/Aufzeichnen-Transcript" "$@"
EOF
chmod +x "$OUT/Aufzeichnen-Transcript.sh" "$OUT/$OUT_NAME" || true

if [[ -f "$OUT/assets/app.png" ]]; then
  HERE_ABS="$(cd "$OUT" && pwd)"
  cat > "$OUT/Aufzeichnen-Transcript.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=Aufzeichnen Transcript
Comment=PC transcript GUI for Aufzeichnen / WebSDR
Exec=${HERE_ABS}/Aufzeichnen-Transcript.sh
Icon=${HERE_ABS}/assets/app.png
Path=${HERE_ABS}
Terminal=false
Categories=AudioVideo;Utility;
StartupNotify=true
EOF
fi

BYTES=$(du -sb "$OUT" | awk '{print $1}')
echo "Paketgröße (unpacked): $((BYTES/1024/1024)) MB"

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
echo "Start: $OUT/Aufzeichnen-Transcript.sh"

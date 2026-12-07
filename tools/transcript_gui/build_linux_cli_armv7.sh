#!/usr/bin/env bash
# Portables armv7/armhf-CLI-Paket OHNE QEMU/PyInstaller.
# Läuft auf x86_64-CI: lädt armhf-ffmpeg, packt Python-Quellen + Launcher.
# Auf dem Pi: einmalig venv+pip; whisper-cli optional per ./build-whisper.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
GUI="$ROOT/tools/transcript_gui"
DIST="$ROOT/dist"
OUT_NAME="Transcript-cli"
OUT="$DIST/$OUT_NAME"
ARCH_TAG="armv7"

cd "$ROOT"
echo "== Portable CLI armv7 (kein QEMU) =="

rm -rf "$OUT"
mkdir -p "$OUT/bin" "$OUT/tools/bin" "$OUT/tools/models" "$OUT/pi"

# --- ffmpeg armhf (Download auf Host, Binary ist armv7) ---
TMP="$(mktemp -d)"
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT
FF_URL="https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-armhf-static.tar.xz"
echo "Download ffmpeg armhf ..."
curl -fL --retry 3 --retry-delay 2 -o "$TMP/ffmpeg.tar.xz" "$FF_URL"
# xz-Magic prüfen
magic="$(od -An -tx1 -N6 "$TMP/ffmpeg.tar.xz" | tr -d ' \n' || true)"
[[ "$magic" == "fd377a585a00" ]] || { echo "ffmpeg-Archiv ungültig"; exit 1; }
tar -xJf "$TMP/ffmpeg.tar.xz" -C "$TMP"
ff="$(find "$TMP" -type f -name ffmpeg -print -quit)"
[[ -n "$ff" ]] || { echo "ffmpeg nicht im Archiv"; exit 1; }
cp -f "$ff" "$OUT/bin/ffmpeg"
cp -f "$ff" "$OUT/tools/bin/ffmpeg"
chmod +x "$OUT/bin/ffmpeg" "$OUT/tools/bin/ffmpeg"

# --- Python-Quellen ---
rsync -a --delete \
  --exclude '__pycache__' --exclude '*.pyc' \
  --exclude 'hf_cache' --exclude 'build_pyi*' --exclude '_staging_bin' \
  --exclude 'dist' --exclude '*.spec' \
  "$GUI/" "$OUT/tools/transcript_gui/"
# Paket-Marker
: > "$OUT/tools/__init__.py"
install -m 644 "$GUI/requirements-cli-armv7.txt" "$OUT/requirements.txt"
for f in transcripts.py runtime_home.py; do
  [[ -f "$ROOT/pi/$f" ]] && install -m 644 "$ROOT/pi/$f" "$OUT/pi/$f"
done
: > "$OUT/pi/__init__.py"

# ggml-Modelle: nur tiny mitpacken (base/small bei Bedarf per Download auf dem Pi)
# Sonst wird das Tar ~650 MB und unbrauchbar für langsame Links.
mkdir -p "$OUT/tools/models"
GGML_BASE="https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
if [[ "${CLI_ARMV7_MODELS:-tiny}" != "none" ]]; then
  for m in ${CLI_ARMV7_MODELS:-tiny}; do
    echo "Download ggml-$m.bin ..."
    curl -fL --retry 3 --retry-delay 2 -o "$OUT/tools/models/ggml-$m.bin" "$GGML_BASE/ggml-$m.bin" || true
  done
fi
# Alias für Launcher-/Doku-Pfade
ln -sfn tools/models "$OUT/models" 2>/dev/null || mkdir -p "$OUT/models"

# --- whisper einmalig auf dem Pi bauen ---
cat > "$OUT/build-whisper.sh" <<'EOF'
#!/usr/bin/env bash
# whisper-cli für armv7 lokal bauen (einmalig; braucht cmake + g++)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
BIN="$HERE/bin"
TBIN="$HERE/tools/bin"
mkdir -p "$BIN" "$TBIN"
if [[ -x "$BIN/whisper-cli" || -x "$TBIN/whisper-cli" ]]; then
  echo "whisper-cli schon vorhanden"
  exit 0
fi
for c in cmake g++ git; do
  command -v "$c" >/dev/null || {
    echo "Fehlt: $c – bitte: sudo apt install build-essential cmake git" >&2
    exit 1
  }
done
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
echo "Clone/build whisper.cpp (kann einige Minuten dauern) ..."
git clone --depth 1 https://github.com/ggml-org/whisper.cpp.git "$TMP/src"
cmake -S "$TMP/src" -B "$TMP/build" -DGGML_NATIVE=OFF -DCMAKE_BUILD_TYPE=Release
cmake --build "$TMP/build" -j"$(nproc 2>/dev/null || echo 2)"
cli="$(find "$TMP/build" -type f -name whisper-cli | head -n1)"
[[ -n "$cli" ]] || { echo "whisper-cli Build fehlgeschlagen"; exit 1; }
cp -f "$cli" "$BIN/whisper-cli"
cp -f "$cli" "$TBIN/whisper-cli"
chmod +x "$BIN/whisper-cli" "$TBIN/whisper-cli"
find "$TMP/build" -type f \( -name 'libwhisper*.so*' -o -name 'libggml*.so*' \) \
  -exec cp -a {} "$BIN/" \; -exec cp -a {} "$TBIN/" \;
echo "OK: $BIN/whisper-cli"
EOF
chmod +x "$OUT/build-whisper.sh"

# --- Launcher ---
cat > "$OUT/Transcript-cli.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
arch="$(uname -m 2>/dev/null || true)"
bits="$(getconf LONG_BIT 2>/dev/null || echo 0)"
dpkg_arch="$(dpkg --print-architecture 2>/dev/null || true)"
# 32-bit Userspace: auch wenn Kernel aarch64 meldet (klassisches Raspbian)
ok=0
case "$arch" in
  armv7l|armv6l|armhf) ok=1 ;;
  aarch64|arm64)
    if [[ "$bits" == "32" || "$dpkg_arch" == "armhf" ]]; then
      ok=1
    fi
    ;;
esac
if [[ "$ok" -ne 1 ]]; then
  echo "Dieses Paket ist für 32-bit ARM (armv7 / armhf Userspace)." >&2
  echo "Aktuell: uname=${arch:-unbekannt} LONG_BIT=${bits} dpkg=${dpkg_arch:-?}." >&2
  echo "Für echtes 64-bit-OS: …-linux-arm64, für PC: …-linux-x64." >&2
  exit 1
fi

export PATH="$HERE/bin:${PATH:-}"
export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
export TRANSCRIPT_DEFAULT_ENGINE="${TRANSCRIPT_DEFAULT_ENGINE:-whisper_cpp}"
export HF_HOME="${HF_HOME:-$HERE/hf_cache}"
export HUGGINGFACE_HUB_CACHE="${HUGGINGFACE_HUB_CACHE:-$HF_HOME/hub}"

VENV="$HERE/.venv"
if [[ ! -x "$VENV/bin/python" ]]; then
  echo "Erstelle Python-venv (einmalig) ..."
  python3 -m venv "$VENV"
  "$VENV/bin/pip" install -U pip setuptools wheel
  "$VENV/bin/pip" install --prefer-binary -r "$HERE/requirements.txt"
fi

if [[ ! -x "$HERE/bin/whisper-cli" ]]; then
  echo "Hinweis: whisper-cli fehlt. Einmalig bauen mit:"
  echo "  ./build-whisper.sh"
  echo "(benötigt: sudo apt install build-essential cmake git)"
fi

exec "$VENV/bin/python" -m tools.transcript_gui.cli "$@"
EOF
chmod +x "$OUT/Transcript-cli.sh"

cp -f "$GUI/dist_readme_cli.md" "$OUT/README.md"
{
  echo ""
  echo "## Architektur"
  echo ""
  echo "Dieses Paket: **linux-armv7** (portabel, kein frozen Binary – Python-venv auf dem Pi)."
  echo ""
  echo "Voraussetzungen auf dem Pi:"
  echo ""
  echo "    sudo apt install python3-venv python3-dev libffi-dev libssl-dev"
  echo "    # für whisper-cli zusätzlich:"
  echo "    sudo apt install build-essential cmake git"
  echo ""
  echo "1. \`./Transcript-cli.sh setup\` – legt \`.venv\` an und installiert pip-Pakete"
  echo "2. \`./build-whisper.sh\` – einmalig whisper-cli bauen"
  echo "3. \`./Transcript-cli.sh run|status\`"
} >> "$OUT/README.md"

TAR="$DIST/${OUT_NAME}-linux-${ARCH_TAG}.tar.gz"
rm -f "$TAR"
tar -C "$DIST" -czf "$TAR" "$OUT_NAME"
TAR_BYTES=$(stat -c%s "$TAR" 2>/dev/null || stat -f%z "$TAR")
echo "Fertig: $OUT"
echo "Tar: $TAR ($((TAR_BYTES / 1024 / 1024)) MB)"
echo "Start auf dem Pi: ./Transcript-cli.sh setup"

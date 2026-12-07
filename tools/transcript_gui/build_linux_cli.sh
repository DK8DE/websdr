#!/usr/bin/env bash
# Linux-CLI-Paket (ohne PySide6, Textual-Setup + run/status).
# ARCH: x86_64 → linux-x64, aarch64 → linux-arm64, armv7l → linux-armv7
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
GUI="$ROOT/tools/transcript_gui"
BIN_LINUX="$ROOT/tools/bin/linux"
BIN="$ROOT/tools/bin"
MODELS="$ROOT/tools/models"
STAGING="$GUI/_staging_bin"
DIST="$ROOT/dist"
OUT_NAME="Transcript-cli"

export TRANSCRIPT_GUI_SLIM="${TRANSCRIPT_GUI_SLIM:-1}"

HOST_ARCH="$(uname -m 2>/dev/null || echo x86_64)"
case "$HOST_ARCH" in
  aarch64|arm64)
    ARCH_TAG="arm64"
    EXPECTED_UNAME="aarch64|arm64"
    REQ_FILE="$GUI/requirements-cli.txt"
    ;;
  armv7l|armv6l|armhf)
    ARCH_TAG="armv7"
    EXPECTED_UNAME="armv7l|armv6l|armhf"
    REQ_FILE="$GUI/requirements-cli-armv7.txt"
    # kein faster-whisper → whisper.cpp mitpacken
    export FORCE_WHISPER_BUILD=1
    export TRANSCRIPT_DEFAULT_ENGINE=whisper_cpp
    ;;
  *)
    ARCH_TAG="x64"
    EXPECTED_UNAME="x86_64|amd64"
    HOST_ARCH="x86_64"
    REQ_FILE="$GUI/requirements-cli.txt"
    ;;
esac

cd "$ROOT"
echo "== Repo: $ROOT  CLI slim=$TRANSCRIPT_GUI_SLIM  arch=$ARCH_TAG ($HOST_ARCH)"

python3 -m pip install -q -U pip setuptools wheel
# armv7/QEMU: lange Timeouts, Binärwheels zuerst (sonst cffi/pynacl aus Source)
python3 -m pip install -q --prefer-binary -r "$REQ_FILE"
python3 -m pip install -q --prefer-binary "pyinstaller>=6.3"

mkdir -p "$BIN_LINUX" "$BIN"
# Altes ffmpeg anderer Architektur nicht wiederverwenden
if [[ -x "$BIN_LINUX/ffmpeg" ]] && command -v file >/dev/null 2>&1; then
  info="$(file -b "$BIN_LINUX/ffmpeg" 2>/dev/null || true)"
  bad=0
  case "$ARCH_TAG" in
    arm64) echo "$info" | grep -qiE 'x86-64|Intel 80386|armv7|EABI5' && bad=1 ;;
    armv7) echo "$info" | grep -qiE 'x86-64|Intel 80386|aarch64' && bad=1 ;;
    x64) echo "$info" | grep -qiE 'aarch64|ARM' && bad=1 ;;
  esac
  if [[ "$bad" -eq 1 ]]; then
    rm -f "$BIN_LINUX/ffmpeg" "$BIN_LINUX/ffprobe" "$BIN/ffmpeg" "$BIN/ffprobe" \
      "$BIN_LINUX/whisper-cli" "$BIN/whisper-cli"
  fi
fi
if [[ ! -x "$BIN_LINUX/ffmpeg" && ! -x "$BIN/ffmpeg" ]]; then
  chmod +x "$GUI/ci_fetch_bins.sh"
  "$GUI/ci_fetch_bins.sh"
elif [[ "$ARCH_TAG" == "armv7" && ! -x "$BIN_LINUX/whisper-cli" && ! -x "$BIN/whisper-cli" ]]; then
  chmod +x "$GUI/ci_fetch_bins.sh"
  FORCE_WHISPER_BUILD=1 SKIP_WHISPER=0 "$GUI/ci_fetch_bins.sh"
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
for c in "$BIN_LINUX/whisper-cli" "$BIN/whisper-cli"; do
  if [[ -x "$c" ]]; then
    cp -f "$c" "$STAGING/whisper-cli"
    chmod +x "$STAGING/whisper-cli"
    find "$(dirname "$c")" -maxdepth 1 -type f \( -name 'lib*.so*' -o -name '*.so*' \) \
      -exec cp -a {} "$STAGING/" \; 2>/dev/null || true
    break
  fi
done
if [[ "$ARCH_TAG" == "armv7" && ! -x "$STAGING/whisper-cli" ]]; then
  echo "ERROR: armv7-CLI braucht whisper-cli (faster-whisper fehlt auf armhf)" >&2
  exit 1
fi

# ggml-Modelle für armv7 mitpacken (Runtime-Download langsam)
if [[ "$ARCH_TAG" == "armv7" ]]; then
  mkdir -p "$MODELS"
  GGML_BASE="https://huggingface.co/ggerganov/whisper.cpp/resolve/main"
  for m in tiny base small; do
    [[ -f "$MODELS/ggml-$m.bin" ]] \
      || curl -fL --retry 3 -o "$MODELS/ggml-$m.bin" "$GGML_BASE/ggml-$m.bin" || true
  done
fi

mkdir -p "$BIN"
cp -f "$STAGING/ffmpeg" "$BIN/ffmpeg"
chmod +x "$BIN/ffmpeg"

WORK="$GUI/build_pyi_cli"
mkdir -p "$WORK"
export TRANSCRIPT_CLI_ARCH="$ARCH_TAG"
python3 -m PyInstaller --noconfirm --clean \
  --distpath "$DIST" --workpath "$WORK" \
  "$GUI/Transcript-cli.spec"

OUT="$DIST/$OUT_NAME"
test -x "$OUT/$OUT_NAME" || test -f "$OUT/$OUT_NAME"

if [[ "$ARCH_TAG" == "armv7" ]]; then
  mkdir -p "$OUT/models"
  for m in tiny base small; do
    [[ -f "$MODELS/ggml-$m.bin" ]] && cp -f "$MODELS/ggml-$m.bin" "$OUT/models/"
  done
  python3 "$GUI/prune_bundle.py" "$OUT" --keep-whisper
else
  python3 "$GUI/prune_bundle.py" "$OUT"
fi

cp -f "$GUI/dist_readme_cli.md" "$OUT/README.md"
{
  echo ""
  echo "## Architektur"
  echo ""
  echo "Dieses Paket: **linux-${ARCH_TAG}** (\`uname -m\` = ${HOST_ARCH})."
  if [[ "$ARCH_TAG" == "armv7" ]]; then
    echo ""
    echo "32-bit ARM: Engine **whisper.cpp** (faster-whisper/ctranslate2 nicht verfügbar)."
  fi
} >> "$OUT/README.md"

cat > "$OUT/Transcript-cli.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
HERE="\$(cd "\$(dirname "\$0")" && pwd)"
BIN="\$HERE/Transcript-cli"
EXPECTED="${EXPECTED_UNAME}"
ARCH_TAG="${ARCH_TAG}"
arch="\$(uname -m 2>/dev/null || true)"
bits="\$(getconf LONG_BIT 2>/dev/null || echo 0)"
dpkg_arch="\$(dpkg --print-architecture 2>/dev/null || true)"
# Pi mit 64-bit-Kernel + 32-bit-Userspace (Raspbian armhf): uname=aarch64, LONG_BIT=32
if [[ "\${ARCH_TAG}" == "arm64" ]] && { [[ "\$bits" == "32" ]] || [[ "\$dpkg_arch" == "armhf" ]]; }; then
  echo "Dieses Paket ist linux-arm64 (64-bit Userspace)." >&2
  echo "Dieses System hat 32-bit Userspace (uname=\${arch:-?} LONG_BIT=\${bits} dpkg=\${dpkg_arch:-?})." >&2
  echo "Bitte …-linux-armv7 verwenden (nicht arm64)." >&2
  exit 1
fi
ok=0
IFS='|' read -ra _ex <<< "\$EXPECTED"
for a in "\${_ex[@]}"; do
  [[ "\$arch" == "\$a" ]] && ok=1 && break
done
if [[ "\$ok" -ne 1 ]]; then
  echo "Dieses Paket ist für Linux \${ARCH_TAG} gebaut (erwartet: \${EXPECTED})." >&2
  echo "Aktuelle Architektur: \${arch:-unbekannt} (LONG_BIT=\${bits})." >&2
  echo "Passendes Release: …-linux-x64 / …-linux-arm64 / …-linux-armv7." >&2
  exit 1
fi
if [[ ! -x "\$BIN" ]]; then
  echo "Binary fehlt: \$BIN" >&2
  exit 1
fi
export LD_LIBRARY_PATH="\$HERE:\${HERE}/_internal:\${HERE}/_internal/bin:\${LD_LIBRARY_PATH:-}"
export HF_HOME="\${HF_HOME:-\$HERE/hf_cache}"
export HUGGINGFACE_HUB_CACHE="\${HUGGINGFACE_HUB_CACHE:-\$HF_HOME/hub}"
if [[ "\${ARCH_TAG}" == "armv7" ]]; then
  export TRANSCRIPT_DEFAULT_ENGINE="\${TRANSCRIPT_DEFAULT_ENGINE:-whisper_cpp}"
fi
exec "\$BIN" "\$@"
EOF
chmod +x "$OUT/Transcript-cli.sh" "$OUT/$OUT_NAME" || true

BYTES=$(du -sb "$OUT" | awk '{print $1}')
echo "CLI-Paketgröße (unpacked): $((BYTES/1024/1024)) MB"

TAR="$DIST/${OUT_NAME}-linux-${ARCH_TAG}.tar.gz"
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
echo "Start: $OUT/Transcript-cli.sh setup|run|status"

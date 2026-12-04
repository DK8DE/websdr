#!/bin/bash
# WebSDR – whisper.cpp (whisper-cli) + ggml-Modell für Transkripte
#
# Idempotent: vorhandene lauffähige Installation bleibt.
# Aufruf (root oder App-User):
#   WEBSDR_HOME=~/websdr REAL_USER=dk8de bash install/install-whisper.sh
#   bash install/install-whisper.sh /home/dk8de/websdr dk8de
#
# Architekturen:
#   armhf  → aus Quellcode bauen (-latomic; 32-Bit-Userland auf Pi)
#   arm64  → vorgefertigtes ubuntu-arm64 Release
#   amd64  → vorgefertigtes ubuntu-x64 Release
set -euo pipefail

WEBSDR_HOME="${1:-${WEBSDR_HOME:-}}"
REAL_USER="${2:-${REAL_USER:-${SUDO_USER:-}}}"
WHISPER_TAG="${WHISPER_TAG:-b5907}"
WHISPER_SRC_TAG="${WHISPER_SRC_TAG:-v1.9.6}"
MODEL_NAME="${WHISPER_MODEL:-base}"
FORCE="${WHISPER_FORCE:-0}"
SKIP_MODEL="${WHISPER_SKIP_MODEL:-0}"

if [[ -z "$WEBSDR_HOME" ]]; then
  if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
    REAL_USER="${REAL_USER:-$SUDO_USER}"
    WEBSDR_HOME="$(getent passwd "$REAL_USER" | cut -d: -f6)/websdr"
  else
    WEBSDR_HOME="${HOME}/websdr"
  fi
fi
if [[ -z "$REAL_USER" || "$REAL_USER" == "root" ]]; then
  if [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
    REAL_USER="$SUDO_USER"
  else
    REAL_USER="$(stat -c %U "$WEBSDR_HOME" 2>/dev/null || echo pi)"
  fi
fi

BIN_DIR="$WEBSDR_HOME/bin"
LIB_DIR="$WEBSDR_HOME/lib"
MODEL_DIR="$WEBSDR_HOME/models"
CLI="$BIN_DIR/whisper-cli"
WRAP="$BIN_DIR/whisper-cli.sh"
MODEL_PATH="$MODEL_DIR/ggml-${MODEL_NAME}.bin"
MODEL_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-${MODEL_NAME}.bin"
VAD_NAME="${WHISPER_VAD_MODEL:-silero-v6.2.0}"
VAD_PATH="$MODEL_DIR/ggml-${VAD_NAME}.bin"
VAD_URL="https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-${VAD_NAME}.bin"

ARCH="$(dpkg --print-architecture 2>/dev/null || uname -m)"
case "$ARCH" in
  armhf|armv7l) ARCH_KEY=armhf ;;
  arm64|aarch64) ARCH_KEY=arm64 ;;
  amd64|x86_64) ARCH_KEY=amd64 ;;
  *) ARCH_KEY="$ARCH" ;;
esac

log() { echo "[whisper] $*"; }

_own() {
  if [[ "$(id -u)" -eq 0 ]]; then
    chown -R "${REAL_USER}:${REAL_USER}" "$@" 2>/dev/null || true
  fi
}

_write_wrapper() {
  mkdir -p "$BIN_DIR" "$LIB_DIR"
  cat > "$WRAP" <<EOF
#!/bin/bash
ROOT="\$(cd "\$(dirname "\$0")/.." && pwd)"
export LD_LIBRARY_PATH="\$ROOT/lib:\$ROOT/bin\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "\$ROOT/bin/whisper-cli" "\$@"
EOF
  chmod +x "$WRAP"
  _own "$WRAP"
}

_patch_config() {
  local cfg="$WEBSDR_HOME/config.json"
  [[ -f "$cfg" ]] || return 0
  python3 - "$cfg" "$WRAP" "$MODEL_PATH" "$VAD_PATH" <<'PY' || true
import json, sys
from pathlib import Path
p, wrap, model, vad = Path(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
try:
    raw = json.loads(p.read_text(encoding="utf-8"))
except Exception:
    raise SystemExit(0)
if not isinstance(raw, dict):
    raise SystemExit(0)
tr = raw.setdefault("transcript", {})
if not isinstance(tr, dict):
    raw["transcript"] = {}
    tr = raw["transcript"]
changed = False
if tr.get("binary") != wrap:
    tr["binary"] = wrap
    changed = True
if tr.get("model_path") != model:
    tr["model_path"] = model
    changed = True
vd = tr.setdefault("vad", {})
if not isinstance(vd, dict):
    tr["vad"] = {}
    vd = tr["vad"]
    changed = True
for k, v in (
    ("enabled", True),
    ("prefilter", True),
    ("threshold", 0.55),
    ("min_speech_ms", 250),
):
    if k not in vd:
        vd[k] = v
        changed = True
if vd.get("model_path") != vad:
    vd["model_path"] = vad
    changed = True
if changed:
    p.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Config: transcript.binary / model_path / vad gesetzt.")
PY
  _own "$cfg"
}

_download_model() {
  if [[ "$SKIP_MODEL" == "1" ]]; then
    log "Modell-Download übersprungen (WHISPER_SKIP_MODEL=1)"
    return 0
  fi
  mkdir -p "$MODEL_DIR"
  if [[ -f "$MODEL_PATH" && "$FORCE" != "1" ]]; then
    local sz
    sz="$(stat -c%s "$MODEL_PATH" 2>/dev/null || echo 0)"
    if [[ "$sz" -gt 1000000 ]]; then
      log "Modell vorhanden: $MODEL_PATH"
      return 0
    fi
  fi
  log "Lade Modell ggml-${MODEL_NAME}.bin …"
  local tmp="${MODEL_PATH}.part"
  if command -v curl >/dev/null; then
    curl -fL --retry 3 -o "$tmp" "$MODEL_URL"
  else
    wget -O "$tmp" "$MODEL_URL"
  fi
  mv -f "$tmp" "$MODEL_PATH"
  _own "$MODEL_DIR"
  log "Modell OK ($(stat -c%s "$MODEL_PATH") Bytes)"
}

_download_vad_model() {
  mkdir -p "$MODEL_DIR"
  if [[ -f "$VAD_PATH" && "$FORCE" != "1" ]]; then
    local sz
    sz="$(stat -c%s "$VAD_PATH" 2>/dev/null || echo 0)"
    if [[ "$sz" -gt 10000 ]]; then
      log "VAD-Modell vorhanden: $VAD_PATH"
      return 0
    fi
  fi
  log "Lade VAD-Modell ggml-${VAD_NAME}.bin …"
  local tmp="${VAD_PATH}.part"
  if command -v curl >/dev/null; then
    curl -fL --retry 3 -o "$tmp" "$VAD_URL"
  else
    wget -O "$tmp" "$VAD_URL"
  fi
  mv -f "$tmp" "$VAD_PATH"
  _own "$MODEL_DIR"
  log "VAD-Modell OK ($(stat -c%s "$VAD_PATH") Bytes)"
}

_install_prebuilt() {
  local asset="$1"
  local url="https://github.com/ggml-org/whisper.cpp/releases/download/${WHISPER_TAG}/${asset}"
  local tmp
  tmp="$(mktemp -d /tmp/websdr-whisper.XXXXXX)"
  # shellcheck disable=SC2064
  trap "rm -rf '$tmp'" RETURN
  log "Lade Prebuild ${asset} (${WHISPER_TAG}) …"
  if ! curl -fL --retry 3 -o "$tmp/w.tgz" "$url"; then
    log "Prebuild-Download fehlgeschlagen: $url"
    return 1
  fi
  tar -xzf "$tmp/w.tgz" -C "$tmp"
  local src
  src="$(find "$tmp" -type f -name whisper-cli | head -1)"
  [[ -n "$src" && -f "$src" ]] || { log "whisper-cli nicht im Archiv"; return 1; }
  mkdir -p "$BIN_DIR" "$LIB_DIR"
  rm -f "$LIB_DIR"/libggml*.so* "$LIB_DIR"/libwhisper*.so* 2>/dev/null || true
  # Shared libs neben dem Binary
  local sdir
  sdir="$(dirname "$src")"
  cp -a "$sdir"/lib*.so* "$LIB_DIR/" 2>/dev/null || true
  cp -a "$src" "$CLI"
  chmod +x "$CLI"
  if ! env LD_LIBRARY_PATH="$LIB_DIR:$BIN_DIR" "$CLI" -h >/dev/null 2>&1; then
    log "Prebuild startet nicht auf dieser Architektur"
    return 1
  fi
  _own "$BIN_DIR" "$LIB_DIR"
  log "Prebuild installiert: $CLI"
}

_build_armhf() {
  log "Baue whisper-cli aus Quellcode (armhf, -latomic) …"
  export DEBIAN_FRONTEND=noninteractive
  if [[ "$(id -u)" -eq 0 ]]; then
    apt-get install -y -qq cmake git build-essential pkg-config >/dev/null
  elif ! command -v cmake >/dev/null || ! command -v g++ >/dev/null; then
    log "Bitte als root: apt install cmake git build-essential"
    return 1
  fi
  local src_root="/home/${REAL_USER}/whisper.cpp"
  if [[ "$(id -u)" -eq 0 ]]; then
    src_root="$(getent passwd "$REAL_USER" | cut -d: -f6)/whisper.cpp"
  fi
  if [[ ! -d "$src_root/.git" ]]; then
    rm -rf "$src_root"
    sudo -u "$REAL_USER" git clone --depth 1 --branch "$WHISPER_SRC_TAG" \
      https://github.com/ggml-org/whisper.cpp.git "$src_root"
  fi
  # Build-Verzeichnis
  local build="$src_root/build-websdr"
  rm -rf "$build"
  sudo -u "$REAL_USER" bash -c "
    set -e
    cd '$src_root'
    cmake -B '$build' -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF \
      -DCMAKE_EXE_LINKER_FLAGS='-Wl,--no-as-needed -latomic -Wl,--as-needed' \
      -DCMAKE_SHARED_LINKER_FLAGS='-Wl,--no-as-needed -latomic -Wl,--as-needed' \
      -DCMAKE_MODULE_LINKER_FLAGS='-Wl,--no-as-needed -latomic -Wl,--as-needed'
    cmake --build '$build' -j\"\$(nproc)\" --target whisper-cli
  "
  local built="$build/bin/whisper-cli"
  [[ -x "$built" ]] || { log "Build fehlgeschlagen"; return 1; }
  mkdir -p "$BIN_DIR" "$LIB_DIR"
  rm -f "$LIB_DIR"/libggml*.so* "$LIB_DIR"/libwhisper*.so* 2>/dev/null || true
  cp -a "$build/bin"/lib*.so* "$LIB_DIR/" 2>/dev/null || true
  cp -a "$built" "$CLI"
  chmod +x "$CLI"
  _own "$BIN_DIR" "$LIB_DIR" "$src_root"
  if ! env LD_LIBRARY_PATH="$LIB_DIR:$BIN_DIR" "$CLI" -h >/dev/null 2>&1; then
    log "Gebautes Binary startet nicht"
    return 1
  fi
  log "armhf-Build installiert: $CLI"
}

# --- main ---
mkdir -p "$BIN_DIR" "$LIB_DIR" "$MODEL_DIR"
_own "$BIN_DIR" "$LIB_DIR" "$MODEL_DIR"

NEED_BIN=1
if [[ "$FORCE" != "1" ]] && [[ -x "$CLI" ]]; then
  if env LD_LIBRARY_PATH="$LIB_DIR:$BIN_DIR" "$CLI" -h >/dev/null 2>&1; then
    NEED_BIN=0
    log "whisper-cli bereits lauffähig"
  else
    log "Vorhandenes whisper-cli unbrauchbar – neu installieren"
  fi
fi

if [[ "$NEED_BIN" == "1" ]]; then
  case "$ARCH_KEY" in
    armhf)
      _build_armhf
      ;;
    arm64)
      _install_prebuilt "whisper-bin-ubuntu-arm64.tar.gz" || _build_armhf
      ;;
    amd64)
      _install_prebuilt "whisper-bin-ubuntu-x64.tar.gz"
      ;;
    *)
      log "Unbekannte Architektur '$ARCH' – versuche Quellbuild"
      _build_armhf
      ;;
  esac
fi

_write_wrapper
_download_model
_download_vad_model
_patch_config

if ! "$WRAP" -h >/dev/null 2>&1; then
  log "FEHLER: Wrapper startet nicht ($WRAP)"
  exit 1
fi
log "Fertig: $WRAP"
log "Modell: $MODEL_PATH"
log "VAD: $VAD_PATH"
exit 0
